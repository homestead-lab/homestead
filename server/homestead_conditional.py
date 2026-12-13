"""Disk safeguards for a signed, explicitly reviewed low-space exception only."""
import homestead_combinations as C
import homestead_kube as KUBE

LH = "/apis/longhorn.io/v1beta2/namespaces/longhorn-system/"
GIB = 1024 ** 3


def scoped(document, target_id):
    """Expose this destination to one route search. Never extend the shared catalogue."""
    row = next((r for r in C.check_conditional(document) if r["id"] == target_id), None)
    if not row:
        return document
    if not C.available(document, row):
        raise ValueError("This conditional set has been withdrawn or includes a blocked version.")
    for old in [*C.rows(document), *C.check_conditional(document)]:
        if (old.get("withdrawn") and row["parts"] == old["parts"] and row["topology"] == old["topology"]
                and old.get("kernel_package_version", row["kernel_package_version"]) == row["kernel_package_version"]
                and C.host_matches(old["host"], row["host"])):
            raise ValueError("This platform set has been withdrawn.")
    if C.installed_record(document, row):
        raise ValueError("A fully tested result is available. Review that set instead.")
    return {**document, C.STATIC: [*document.get(C.STATIC, []), row]}


def headroom(read, previous=None):
    """Require a complete, fresh inventory and pin disk identities, never free-byte readings."""
    try:
        nodes = KUBE.items("/api/v1/nodes", read=read)
        hosts = {n["metadata"]["name"] for n in nodes}
        storage = KUBE.items(LH + "nodes", read=read)
        if (len(nodes) != 3 or len(hosts) != 3 or len(storage) != 3
                or {n["metadata"]["name"] for n in storage} != hosts):
            raise ValueError("All three hosts must report their storage disks.")
        for n in nodes:
            conditions = {c["type"]: c["status"] for c in n["status"]["conditions"]}
            if n["metadata"].get("deletionTimestamp") or conditions.get("Ready") != "True" or conditions.get("DiskPressure") != "False":
                raise ValueError(f"Check disk pressure and readiness on {n['metadata']['name']}.")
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
                        or conditions.get("Ready") != "True" or conditions.get("Schedulable") != "True"
                        or any(type(v) is not int for v in (total, free, reserved))
                        or not 0 <= reserved < total or not 0 <= free <= total):
                    raise ValueError(f"{label} must be healthy, available and reporting its free space.")
                seen.add(uid)
                floor = max(reserved, (total * int(value) + 99) // 100)
                needed = floor + max(10 * GIB, (total + 19) // 20)
                if free < needed:
                    raise ValueError(f"{label} needs {(needed-free + GIB - 1)//GIB} GiB more free space. "
                                     "Free space on this disk before reviewing the update.")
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


def offers(document, observed, versions, read, planner, blocker):
    candidates = []
    for row in reversed(C.check_conditional(document)):
        if not C.available(document, row) or row["topology"] != observed["topology"] or row["parts"].keys() != observed["parts"].keys():
            continue
        try:
            doc = scoped(document, row["id"])
        except ValueError:
            continue
        item = {"target": row}
        if not C.host_matches(row["host"], observed["host"]) or row["kernel_package_version"] != observed.get("kernel_package_version"):
            item["reason"] = "Requires matching host settings and kernel package " + row["kernel_package_version"] + "."
        elif observed["parts"] == row["parts"]:
            item["reason"] = "You are running this conditional set. Keep free space on every storage disk."
        else:
            result = planner(doc, observed, versions, row["id"])
            if not result["steps"]:
                item["reason"] = result["reason"]
            elif reason := blocker(result["steps"]):
                item["reason"] = reason
            else:
                try:
                    item["disk_count"] = len(headroom(read))
                    return [item]
                except ValueError as error:
                    item["reason"] = str(error)
                    return [item]
        candidates.append(item)
    return candidates[:1]
