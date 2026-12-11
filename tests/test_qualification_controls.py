"""A PR control must prove its positive workloads, exact rejection and independent recovery."""
import copy
import unittest

from test_rolling_kernel import PACKAGES, proof as kernel_proof
from test_tested_combinations import ci, FIXTURE, receipt, REVISION, RUN, with_kernel_evidence


def checkout(trial, phase, control="ordinary"):
    if "kernel" in trial:
        result = kernel_proof(trial, phase)
    else:
        result = with_kernel_evidence(receipt(trial, phase))
        if trial["target"]["topology"] == ci.combinations.HA:
            for prefix, guest in result["guests"].items():
                for stage in ("before", "after", "after_restart"):
                    rows = [dict(name=f"node{i}", address=f"192.0.2.{i}", uid=f"uid{i}", machine_id=f"machine{i}",
                                 boot_id=("reboot" if stage == "after_restart" else "boot") + str(i),
                                 ready=True, role="server", host=trial["target"]["host"], kubelet=trial["target"]["parts"]["k3s"])
                            for i in (1, 2, 3)]
                    guest["nodes_" + stage] = rows
                    version = guest["kernel_packages"][stage]["single-node"]
                    guest["kernel_packages"][stage] = {r["address"]: version for r in rows}
                if prefix == "pressure":
                    guest["pressure_nodes"] = [r["name"] for r in rows]
        if phase == "upgrade":
            part = ci.transition(trial["source"], trial["target"])
            src = ci.parts.REGISTRY[part].release
            for guest in result["guests"].values():
                guest["operation"]["validated_only_refusal"] = {
                    "inventory": {"installed": trial["source"]["parts"][part], "target": trial["target"]["parts"][part],
                                  "source": src[0] if isinstance(src, tuple) else ci.components.GITHUB.format(src)},
                    "status": 400, "reason": "No signed tested combination matches this update on this cluster.", "upgrade_started": False}
    if control == "ordinary":
        del result["guests"]["pressure"]
    return dict(result, build="checkout", attempt=1, control=control)


def inject_control(result):
    pressure = result["guests"]["pressure"]
    read = {mode: dict(verified=True, reader=f"pressure-{mode}-reader", detail="original marker matched") for mode in ("rwo", "rwx")}
    pressure["checks"] = [
        dict(check="disk-pressure-restart", passed=False, before_restart=read, volumes={
            "rwo": dict(read["rwo"], verified=False, detail="reader pod still pending"), "rwx": read["rwx"]}),
        dict(check="pressure-relief", passed=True, restored_free_space_floor="25", elapsed_seconds=46, volumes=read)]
    snapshots = {}
    for stage in ("before", "blocked", "relieved"):
        ha = result["trial"]["target"]["topology"] == ci.combinations.HA
        observed = pressure.get("nodes_after" if stage == "before" else "nodes_after_restart") or []
        boots = {r["name"]: r["boot_id"] for r in observed} if ha else {"node1": "boot" if stage == "before" else "reboot"}
        nodes = {node: {"disk-" + node: {"ready": True, "schedulable": stage == "relieved",
                                         "reason": "" if stage == "relieved" else "DiskPressure"}} for node in boots}
        volumes = {}
        for mode in ("rwo", "rwx"):
            failed = mode == "rwo" and stage == "blocked"
            node = next(iter(boots))
            rep = dict(uid=mode + "-replica", node=node, disk="disk-" + node, healthy_at="timestamp", active=True,
                       failed_at="later" if failed else "", mode="" if failed else "RW", state="stopped" if failed else "running")
            volumes[mode] = dict(pvc_uid=mode + "-claim", pv=mode, pv_uid=mode + "-pv", uid=mode + "-vol", engine_uid=mode + "-eng",
                                 state="detached" if failed else "attached", robustness="faulted" if failed else "healthy",
                                 desired=1, replicas=[rep], salvage_requested=failed, zero_salvage=failed)
        snapshots[stage] = dict(boots=boots, nodes=nodes, volumes=volumes, auto_salvage=True, floor="25" if stage == "relieved" else "99")
    pressure["pressure_control"] = dict(snapshots, original_floor="25", marker_wait_seconds=601, marker_mismatch=False)
    pressure["kernel_packages_after_relief"] = pressure["kernel_packages"]["after_restart"]
    pressure["after_relief"] = pressure["after_restart"]
    if "nodes_after_restart" in pressure:
        pressure["nodes_after_relief"] = pressure["nodes_after_restart"]
    if result["phase"] == "upgrade":
        pressure["after_upgrade_relief"] = pressure.pop("after_upgrade_restart")
    return result


class CheckoutQualificationTests(unittest.TestCase):
    def setUp(self):
        self.plans = ci.checkout_plans(FIXTURE, PACKAGES)
        self.trial = self.plans["fresh"]
        self.result = inject_control(checkout(self.trial, "fresh", "pressure"))

    def test_recovered_rejection_qualifies_validator_but_fails_canonical_verification(self):
        self.assertEqual("negative-control", ci.qualify_checkout(self.result, self.trial, "fresh", RUN, REVISION, "pressure"))
        with self.assertRaises(ValueError):
            ci.validate_receipt(self.result, self.trial, "fresh", RUN, REVISION)
        with self.assertRaisesRegex(ValueError, "only published releases"):
            ci.record({}, self.trial, [self.result], RUN, REVISION)
        fresh = checkout(self.plans["fresh"], "fresh")
        self.assertEqual("ordinary-positive", ci.qualify_checkout(fresh, self.plans["fresh"], "fresh", RUN, REVISION, "ordinary"))

    def test_stopped_original_copy_can_retain_its_last_rw_engine_mode(self):
        # Replica CR observations from job 150115252199. The engine retained RW on the detached volume.
        ctl = self.result["guests"]["pressure"]["pressure_control"]
        for stage, state, failed_at in (("before", "running", ""), ("blocked", "stopped", "2026-12-11T16:33:58Z"),
                                        ("relieved", "running", "")):
            rep = ctl[stage]["volumes"]["rwo"]["replicas"][0]
            rep.update(uid="70b7a390-e32a-4f1f-8bde-6804bd08776f", healthy_at="2026-12-11T16:31:46Z",
                       failed_at=failed_at, state=state, mode="RW")
        self.assertEqual("negative-control", ci.qualify_checkout(self.result, self.trial, "fresh", RUN, REVISION, "pressure"))
        blocked = ctl["blocked"]["volumes"]["rwo"]["replicas"][0]
        for changed in ({"state": "running"}, {"state": "error"}, {"healthy_at": "changed"}, {"failed_at": ""}):
            with self.subTest(changed=changed), unittest.mock.patch.dict(blocked, changed), self.assertRaises(ValueError):
                ci.qualify_checkout(self.result, self.trial, "fresh", RUN, REVISION, "pressure")

    def test_unrelated_failures_lost_data_distributed_storage_and_identity_changes_never_qualify(self):
        changes = [
            lambda s,p,c: s["checks"].pop(),
            lambda s,p,c: p["checks"][0]["before_restart"]["rwx"].update(verified=False),
            lambda s,p,c: p["checks"][0]["volumes"]["rwo"].update(detail="marker contents differ"),
            lambda s,p,c: p["checks"][1]["volumes"]["rwo"].update(verified=False),
            lambda s,p,c: p["checks"][1]["volumes"]["rwx"].update(reader="pressure-rwo-reader"),
            lambda s,p,c: p.update(error="installation timed out"),
            lambda s,p,c: p.update(after_relief={}),
            lambda s,p,c: c.pop("marker_mismatch"),
            lambda s,p,c: c.update(marker_mismatch=True),
            lambda s,p,c: c.update(marker_wait_seconds=598),
            lambda s,p,c: c["before"].update(floor="98"),
            lambda s,p,c: c["blocked"]["volumes"]["rwo"].update(zero_salvage=False),
            lambda s,p,c: c["blocked"]["volumes"]["rwo"].update(salvage_requested=False),
            lambda s,p,c: c["blocked"]["volumes"]["rwo"]["replicas"][0].update(disk="other"),
            lambda s,p,c: c["relieved"]["volumes"]["rwo"].update(pv_uid="new"),
            lambda s,p,c: c["relieved"]["volumes"]["rwo"]["replicas"][0].update(uid="other"),
            lambda s,p,c: next(iter(next(iter(c["blocked"]["nodes"].values())).values())).update(reason="DiskNotReady"),
            lambda s,p,c: c["before"].update(boots=c["blocked"]["boots"]),
            lambda s,p,c: c["relieved"].update(floor="1"),
        ]
        for mutate in changes:
            result = copy.deepcopy(self.result)
            pressure = result["guests"]["pressure"]
            mutate(result["guests"]["smoke"], pressure, pressure["pressure_control"])
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                ci.qualify_checkout(result, self.trial, "fresh", RUN, REVISION, "pressure")

    def test_workflow_summary_requires_planned_trials_same_attempt_and_actual_negative(self):
        files = {role: checkout(self.plans[role], phase) for role, phase in ci.CHECKOUT_PHASES.items()}
        files["fresh"] = checkout(self.plans["fresh"], "fresh", "pressure")
        with self.assertRaisesRegex(ValueError, "observations are missing"):
            ci.qualification_summary(self.plans, files, RUN, REVISION, 1)
        files["fresh"] = self.result
        outcomes = ci.qualification_summary(self.plans, files, RUN, REVISION, 1)
        self.assertEqual("negative-control", outcomes["fresh"])
        self.assertEqual(["ordinary-positive"] * 4, [outcome for role,outcome in outcomes.items() if role != "fresh"])
        for edit in (lambda f: f.pop("fresh"), lambda f: f["fresh"].update(attempt=2),
                     lambda f: f["upgrade"].update(run=RUN + "1"), lambda f: f["fresh"].update(revision="b" * 40),
                     lambda f: f["fresh"].update(build="release"), lambda f: f.update(upgrade=f["upgrade-kube-vip"]),
                     lambda f: f["upgrade"]["guests"]["smoke"]["operation"]["validated_only_refusal"].update(upgrade_started=True),
                     lambda f: f["upgrade"]["guests"]["smoke"]["operation"]["validated_only_refusal"]["inventory"].update(source="local"),
                     lambda f: f["rolling-kernel-ha3"]["guests"]["smoke"]["kernel_roll"][-1]["quorum"].update(nonce="changed"),
                     lambda f: f["rolling-kernel-ha3"]["guests"]["smoke"]["kernel_roll"].pop(),
                     lambda f: f["rolling-kernel-ha3"]["guests"]["smoke"].pop("after_upgrade_restart")):
            altered = copy.deepcopy(files)
            edit(altered)
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                ci.qualification_summary(self.plans, altered, RUN, REVISION, 1)
        with self.assertRaisesRegex(ValueError, "three-server rolling"):
            ci.qualification_summary(dict(self.plans, **{"rolling-kernel-ha3": self.plans["upgrade"]}), files, RUN, REVISION, 1)
