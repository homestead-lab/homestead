"""Recognize one real, recoverable Longhorn pressure failure in a disposable PR control."""


MODES = {"rwo", "rwx"}


def _readers(rows, *, passed):
    if not isinstance(rows, dict) or rows.keys() != MODES:
        raise ValueError("Both original pressure readers must independently report a result")
    for mode, row in rows.items():
        if (row.get("reader") != f"pressure-{mode}-reader" or type(row.get("verified")) is not bool
                or (passed and not row["verified"]) or not row.get("detail")
                or (row["verified"] and row["detail"] != "original marker matched")
                or row["detail"] == "marker contents differ"):
            raise ValueError("Expected original files or an unavailable reader, never altered file contents")


def _disks(snapshot, *, pressured):
    disks = {}
    nodes = snapshot.get("nodes")
    if not isinstance(nodes, dict) or len(nodes) not in (1, 3):
        raise ValueError("The control needs the actual disks on each guest")
    for node, entries in nodes.items():
        if not node or not entries:
            raise ValueError("Missing guest or disk identity")
        for uid, entry in entries.items():
            if (not uid or uid in disks or entry.get("ready") is not True
                    or entry.get("schedulable") is not (not pressured)
                    or (pressured and entry.get("reason") != "DiskPressure")):
                raise ValueError("The same Ready disks must show DiskPressure at 99% and become schedulable after relief")
            disks[uid] = node
    return disks


def _volume_identity(snapshot):
    rows = snapshot.get("volumes") or {}
    if rows.keys() != MODES:
        raise ValueError("The pressure evidence must identify both volumes")
    identities = {mode: tuple(row.get(k) for k in ("pvc_uid", "pv", "pv_uid", "uid", "engine_uid")) for mode, row in rows.items()}
    if not all(all(ids) for ids in identities.values()) or any(a == b for a, b in zip(*identities.values())):
        raise ValueError("The two original volumes, claims and engines must be identified independently")
    return identities


def healthy_copies(snapshot, boots, *, pressured):
    """Reject a degraded start, including a stale copy that could later be salvaged."""
    disks = _disks(snapshot, pressured=pressured)
    floor = snapshot.get("floor")
    if (len(boots) != 3 or snapshot.get("boots") != boots or set(disks.values()) != set(boots)
            or snapshot.get("auto_salvage") is not True or not isinstance(floor, str) or not floor.isdecimal()
            or (floor != "99" if pressured else int(floor) >= 99)):
        raise ValueError("Expected the three original servers and the correct free-space limit")
    identity = _volume_identity(snapshot)
    for mode, row in snapshot["volumes"].items():
        copies = row.get("replicas") or []
        if (row.get("state") != "attached" or row.get("robustness") != "healthy"
                or row.get("salvage_requested") is not False or type(row.get("desired")) is not int
                or row["desired"] != len(copies) or len(copies) < 2
                or len({r.get("node") for r in copies}) != len(copies)
                or len({r.get("uid") for r in copies}) != len(copies)
                or any(not r.get("uid") or r.get("node") not in boots or disks.get(r.get("disk")) != r["node"]
                       or r.get("active") is not True or r.get("state") != "running" or r.get("mode") != "RW"
                       or not r.get("healthy_at") or r.get("failed_at") != "" for r in copies)):
            raise ValueError(f"Every {mode} copy must be healthy and read/write on a separate host before the restart")
        identity[mode] += tuple(sorted((r["uid"], r["node"], r["disk"], r["healthy_at"]) for r in copies))
    return identity


def verify_baseline(baseline, boots, checks=()):
    original = healthy_copies(baseline.get("normal", {}), boots, pressured=False)
    if healthy_copies(baseline.get("pressured", {}), boots, pressured=True) != original:
        raise ValueError("The original healthy copies must remain in service until the power cut")
    for check in checks:
        if check["check"] == "pressure-relief" and check.get("restored_free_space_floor") != baseline["normal"]["floor"]:
            raise ValueError("The recovery must restore the measured free-space limit")


def verify(guest):
    """Raise unless the failed restart and the separate recovery satisfy the complete control."""
    if guest.get("error"):
        raise ValueError("An unrelated guest error cannot qualify a pressure control")
    rows = guest.get("checks") or []
    by_name = {r.get("check"): r for r in rows}
    if len(rows) != 2 or by_name.keys() != {"disk-pressure-restart", "pressure-relief"}:
        raise ValueError("The expected pressure restart and relief observations are missing or ambiguous")
    reboot, relief = by_name["disk-pressure-restart"], by_name["pressure-relief"]
    if reboot.get("passed") is not False or relief.get("passed") is not True or any(r.get("blocked_by") for r in rows):
        raise ValueError("Expect exactly a failed pressure restart and a separately successful recovery")
    _readers(reboot.get("before_restart"), passed=True)
    _readers(reboot.get("volumes"), passed=False)
    _readers(relief.get("volumes"), passed=True)
    failed = [mode for mode, row in reboot["volumes"].items() if not row["verified"]]
    control = guest.get("pressure_control") or {}
    wait = control.get("marker_wait_seconds")
    original = control.get("original_floor")
    if (not failed or type(wait) is not int or wait < 600 or control.get("marker_mismatch") is not False
            or not isinstance(original, str) or not original.isdecimal() or not 0 <= int(original) < 99
            or relief.get("restored_free_space_floor") != original or type(relief.get("elapsed_seconds")) is not int
            or relief["elapsed_seconds"] < 0):
        raise ValueError("The full marker timeout and restoration of the original free-space floor must be observed")
    before, blocked, relieved = (control.get(stage) or {} for stage in ("before", "blocked", "relieved"))
    for stage, floor in ((before, "99"), (blocked, "99"), (relieved, original)):
        if stage.get("floor") != floor or stage.get("auto_salvage") is not True:
            raise ValueError("The control requires automatic salvage and the exact observed disk floors")
    disks = _disks(before, pressured=True)
    if disks != _disks(blocked, pressured=True) or disks != _disks(relieved, pressured=False):
        raise ValueError("Disk identities changed across the pressure control")
    boots = [stage.get("boots") or {} for stage in (before, blocked, relieved)]
    if (any(set(group) != set(disks.values()) or not all(group.values()) or len(set(group.values())) != len(group)
            for group in boots) or set(boots[0].values()) & set(boots[1].values()) or boots[1] != boots[2]):
        raise ValueError("All guest hosts must reboot once and retain that boot through recovery")
    identities = _volume_identity(before)
    if identities != _volume_identity(blocked) or identities != _volume_identity(relieved):
        raise ValueError("A volume, engine or claim was replaced during the pressure control")
    for mode in MODES:
        old, stuck, recovered = (stage["volumes"][mode] for stage in (before, blocked, relieved))
        if (old.get("state") != "attached" or old.get("robustness") != "healthy"
                or recovered.get("state") != "attached" or recovered.get("robustness") not in ("healthy", "degraded")):
            raise ValueError("Both original volumes must be healthy before the cut and readable after recovery")
        if mode not in failed:
            continue
        originals = old.get("replicas") or []
        if (not originals or type(old.get("desired")) is not int or old["desired"] != len(originals)
                or len({r.get("uid") for r in originals}) != len(originals)
                or any(not r.get("uid") or r.get("active") is not True or not r.get("healthy_at") or r.get("failed_at")
                       or not r.get("node") or disks.get(r.get("disk")) != r["node"]
                       or r.get("state") != "running" or r.get("mode") != "RW" for r in originals)):
            raise ValueError("Every original copy of the blocked volume must be healthy on a measured disk")
        failed_replicas = stuck.get("replicas") or []
        copies = {r.get("uid"): r for r in failed_replicas}
        if (stuck.get("desired") != old["desired"] or recovered.get("desired") != old["desired"]
                or stuck.get("state") != "detached" or stuck.get("robustness") != "faulted" or stuck.get("zero_salvage") is not True
                or stuck.get("salvage_requested") is not True or len(copies) != len(failed_replicas)
                or set(copies) != {r["uid"] for r in originals}):
            raise ValueError("Longhorn must report zero auto-salvage candidates for the blocked original volume")
        for r in originals:
            now = copies[r["uid"]]
            if (now.get("active") is not True or now.get("node") != r["node"] or now.get("disk") != r["disk"] or not now.get("failed_at")
                    or now.get("state") not in ("stopped", "error")):
                raise ValueError("The previously healthy, now failed copies must remain on their original disks")
            # A stopped Longhorn v1 engine can retain its last RW replicaModeMap through a failed salvage.
            # Accept that historical mode only on a stopped copy with the same pre-cut healthy timestamp.
            if now.get("mode") == "RW" and (now["state"] != "stopped" or now.get("healthy_at") != r["healthy_at"]):
                raise ValueError("The engine's retained RW mode must belong to the stopped original replica")
        if not any(r.get("uid") in copies and r.get("disk") == copies[r["uid"]]["disk"] and r.get("active") is True
                   and r.get("mode") == "RW" and r.get("state") == "running" for r in recovered.get("replicas") or []):
            raise ValueError("At least one original copy of the blocked volume must return to read/write service")
