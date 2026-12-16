"""Disk safeguards for a signed, explicitly reviewed low-space exception only."""
import hashlib
import json

import homestead_combinations as C
import homestead_kube as KUBE

LH = "/apis/longhorn.io/v1beta2/namespaces/longhorn-system/"
GIB = 1024 ** 3


def _eligible(document, row, history):
    if not C.available(document, row):
        raise ValueError("This set has been withdrawn or includes a blocked version.")
    for old in history:
        if (old.get("withdrawn") and row["parts"] == old["parts"] and row["topology"] == old["topology"]
                and old.get("kernel_package_version", row["kernel_package_version"]) == row["kernel_package_version"]
                and C.host_matches(old["host"], row["host"])):
            raise ValueError("This platform set has been withdrawn.")
    if C.installed_record(document, row):
        raise ValueError("A fully tested result is available. Review that set instead.")


def shared_platforms(document):
    """One-host k3s can review the same versions. Never copy install or kernel upgrade authority."""
    history = C.rows(document)
    all_rows = [*history, *C.check_conditional(document)]
    for source in [*validated(document), *history]:
        revision = source.get("kernel_package_version")
        if (source["topology"] != C.HA or "k3s" not in source["parts"]
                or not C.valid_kernel_package_version(revision) or not C.available(document, source)):
            continue
        if any(r.get("withdrawn") and r["parts"] == source["parts"]
               and r.get("kernel_package_version", revision) == revision
               and C.host_matches(r["host"], source["host"]) for r in all_rows):
            continue
        view = dict(source, topology="single-node", tested_topology=C.HA, evidence_id=source["id"],
                    upgrades_from=[], kernel_upgrades_from=[])
        if C.installed_record(document, view):
            continue
        view["id"] = C.observed_identity(view)
        yield view


def guarded_steps(document, topology):
    """Prevent generic intermediate-step consent from bypassing a required disk review."""
    if topology == "single-node":
        for row in [*C.check_conditional(document), *C.rows(document)]:
            if row["topology"] == C.HA and "k3s" in row["parts"] and row.get("kernel_package_version"):
                yield dict(row, topology=topology)
    else:
        yield from C.check_conditional(document)


def scoped(document, target_id, topology=C.HA):
    """Expose this destination to one route search. Never extend the shared catalogue."""
    if topology == "single-node":
        target = next((r for r in shared_platforms(document) if r["id"] == target_id), None)
        if target:
            return {**document, C.STATIC: [*document.get(C.STATIC, []), target]}
        return document
    failures = C.check_conditional(document)
    row = next((r for r in failures if r["id"] == target_id), None)
    if not row:
        return document
    _eligible(document, row, [*C.rows(document), *failures])
    target = next((r for r in C.warning_rows(document) if r["id"] == target_id), row)
    return {**document, C.STATIC: [*document.get(C.STATIC, []), target]}


def validated(document):
    """Public display only. Respect the same withdrawals as the review path."""
    history = [*C.rows(document), *C.check_conditional(document)]
    for row in C.warning_rows(document):
        try:
            _eligible(document, row, history)
        except ValueError:
            continue
        yield row


class LowSpace(ValueError):
    """The cluster has reported pressure or a measured shortfall."""


def headroom(read, previous=None, *, topology=C.HA):
    """Require a complete, fresh inventory and pin disk identities, never free-byte readings."""
    try:
        nodes = KUBE.items("/api/v1/nodes", read=read)
        hosts = {n["metadata"]["name"] for n in nodes}
        storage = KUBE.items(LH + "nodes", read=read)
        expected = {"single-node": 1, C.HA: 3}.get(topology)
        if (len(nodes) != expected or len(hosts) != expected or len(storage) != expected
                or {n["metadata"]["name"] for n in storage} != hosts):
            raise ValueError("Check that every host is reporting its storage disks.")
        for n in nodes:
            conditions = {c["type"]: c["status"] for c in n["status"]["conditions"]}
            if conditions.get("DiskPressure") == "True":
                raise LowSpace(f"{n['metadata']['name']} reports disk pressure. Check its storage before updating.")
            if n["metadata"].get("deletionTimestamp") or conditions.get("Ready") != "True" or conditions.get("DiskPressure") != "False":
                raise ValueError(f"Check host readiness and storage on {n['metadata']['name']}.")
        value = read(LH + "settings/storage-minimal-available-percentage")["value"]
        if not isinstance(value, str) or not value.isdecimal() or not 0 < int(value) < 100:
            raise ValueError("Cannot verify the Longhorn free-space reserve.")
        disks, seen = [], set()
        for node in storage:
            host = node["metadata"]["name"]
            configured, observed = node["spec"]["disks"], node["status"]["diskStatus"]
            if (node["metadata"].get("deletionTimestamp") or not configured or configured.keys() != observed.keys()
                    or node["spec"].get("allowScheduling") is not True or node["spec"].get("evictionRequested")):
                raise ValueError(f"Cannot verify every storage disk on {host}.")
            for name, spec in configured.items():
                label = f"{host} / {name}"
                disk = observed[name]
                uid = disk["diskUUID"]
                conditions = {c["type"]: c["status"] for c in disk["conditions"]}
                total, free, reserved = disk["storageMaximum"], disk["storageAvailable"], spec["storageReserved"]
                if (not uid or uid in seen or spec.get("allowScheduling") is not True or spec.get("evictionRequested")
                        or conditions.get("Ready") != "True"
                        or any(type(v) is not int for v in (total, free, reserved))
                        or not 0 <= reserved < total or not 0 <= free <= total):
                    raise ValueError(f"{label} must be healthy, available and reporting its free space.")
                seen.add(uid)
                floor = max(reserved, (total * int(value) + 99) // 100)
                needed = floor + max(10 * GIB, (total + 19) // 20)
                if free < needed:
                    raise LowSpace(f"{label} needs {(needed-free + GIB - 1)//GIB} GiB more free space. "
                                   "Free space on this disk before updating.")
                if conditions.get("Schedulable") != "True":
                    raise ValueError(f"{label} is unavailable for new copies. Check the disk before updating.")
                disks.append(dict(name=label, uid=uid, minimum=needed, free=free))
        disks.sort(key=lambda d: d["name"])
        def inventory(rows):
            return [(r["name"], r["uid"], r["minimum"]) for r in rows]
        if previous is not None and inventory(previous) != inventory(disks):
            raise ValueError("The disk list or its required free space changed. Review this update again.")
        return disks
    except ValueError:
        raise
    except Exception as error:
        raise ValueError("Could not verify free space on every disk. Refresh storage before continuing.") from error


def disk_check(read, topology, *, pin=False):
    """Report the local check separately from the catalogue's simulated failure."""
    try:
        disks = headroom(read, topology=topology)
        check = {"state": "ready", "count": len(disks)}
        if pin:
            inventory = [(d["name"], d["uid"], d["minimum"]) for d in disks]
            check["inventory"] = hashlib.sha256(json.dumps(inventory).encode()).hexdigest()
        return check
    except LowSpace as error:
        return {"state": "low", "reason": str(error)}
    except ValueError as error:
        return {"state": "unknown", "reason": str(error)}


def review_longhorn(document, observed, versions, next_step, read, component):
    """Only a direct storage change with independent rolling proof can use the storage dialog."""
    if (component.get("how") != "helmchart" or observed["topology"] != C.HA
            or not C.valid_kernel_package_version(observed.get("kernel_package_version"))
            or not C.available_host(document, observed["host"])):
        return None, None
    here = observed["parts"]["longhorn"]
    eligible = {}
    for row in validated(document):
        version = row["parts"]["longhorn"]
        if (version in versions and C.supported_step(here, version)
                and C.matches_installed(document, row, dict(observed, parts=dict(observed["parts"], longhorn=version)))):
            eligible[version] = row
    target = next_step(here, list(eligible))
    if not target:
        return None, None
    check = disk_check(read, observed["topology"], pin=True)
    if check["state"] != "ready":
        component["versions_note"] = check["reason"]
        return None, check
    destination = eligible[target]
    component["held"] = [entry for entry in component["held"] if entry["version"] != target]
    component["versions_note"] = ""
    component["tested_upgrade"] = {
        **C.platform_proof(document, observed, destination),
        "storage_review": check["inventory"], "disk_count": check["count"],
        "rolling_run": destination["rolling_run"]}
    return target, check


def offers(document, observed, versions, read, planner, blocker, *, checked=None):
    candidates = []
    warnings = {r["id"]: r for r in C.warning_rows(document)}
    failures = C.check_conditional(document)
    history = [*C.rows(document), *failures]
    choices = (list(reversed(list(shared_platforms(document)))) if observed["topology"] == "single-node"
               else sorted(reversed(failures), key=lambda r: r["id"] not in warnings))
    for row in choices:
        if not C.available(document, row) or row["topology"] != observed["topology"] or row["parts"].keys() != observed["parts"].keys():
            continue
        try:
            _eligible(document, row, history)
        except ValueError:
            continue
        row = warnings.get(row["id"], row)
        item = {"target": row}
        if not C.host_matches(row["host"], observed["host"]) or row["kernel_package_version"] != observed.get("kernel_package_version"):
            item["reason"] = "Requires matching host settings and kernel package " + row["kernel_package_version"] + "."
        elif observed["parts"] == row["parts"]:
            if "rolling_run" in row or "tested_topology" in row:
                continue  # The installed card already shows this warning.
            item["reason"] = "You are running this conditional set. Keep free space on every storage disk."
        else:
            doc = {**document, C.STATIC: [*document.get(C.STATIC, []), row]}
            result = planner(doc, observed, versions, row["id"])
            if not result["steps"]:
                item["reason"] = result["reason"]
            elif reason := blocker(result["steps"]):
                item["reason"] = reason
            else:
                check = checked or disk_check(read, observed["topology"])
                item["disk_check"] = check
                if check["state"] == "ready":
                    item["disk_count"] = check["count"]
                else:
                    item["reason"] = check["reason"]
                return [item]
        candidates.append(item)
    return candidates[:1]
