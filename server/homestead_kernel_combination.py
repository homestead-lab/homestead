"""Find the signed kernel upgrade that every host in this cluster can complete."""
import homestead_combinations as COMBINATIONS
import homestead_validated as VALIDATED


def offer(document, spec, hosts, name):
    source = hosts.get(name)
    if not source or not COMBINATIONS.valid_kernel_package_version(source[1]):
        return {"reason": "Refresh host information to identify the running kernel package."}
    current = {**spec, "host": {**spec["host"], "kernel": source[0]}, "kernel_package_version": source[1]}
    observed = set(hosts.values())
    for row in reversed(COMBINATIONS.rows(document)):
        target = (row["host"]["kernel"], row.get("kernel_package_version"))
        if target == source or not observed <= {source, target}:
            continue
        if not row.get("kernel_upgrades_from") or not COMBINATIONS.valid_kernel_package_version(target[1]):
            continue
        dest = COMBINATIONS.kernel_transition(document, current, source[1], *target)
        if not dest or dest["id"] != row["id"]:
            continue
        for edge in dest["kernel_upgrades_from"]:
            baseline = next((r for r in COMBINATIONS.rows(document) if r["id"] == edge["id"]), None)
            if (baseline and COMBINATIONS.matches_installed(document, baseline, current)
                    and edge["from_version"] == source[1] and edge["to_version"] == target[1]):
                return {"from": source[0], "from_version": source[1], "kernel": target[0], "version": target[1],
                        "source_id": edge["id"], "target_id": row["id"], "run": edge["run"]}
    return {"no_match": True, "reason": "No signed kernel upgrade matches the versions running on these hosts."}


def updates(names, *, live=False, restarting=None):
    import homestead_components as COMPONENTS
    import homestead_live_combination as LIVE
    if not names or VALIDATED.settings()["host"] != "validated":
        return {}
    document = VALIDATED.combination_catalog()
    if any(row.get("kernel_upgrades_from") for row in COMBINATIONS.rows(document)):
        try:
            hosts = {}
            reader = LIVE.host_reader(live, document, restarting=restarting) if restarting else LIVE.host_reader(live, document)
            spec = LIVE.current(COMPONENTS.kget, COMPONENTS.NETWORK_PARTS, reader,
                                kernel_hosts=hosts)
            return {name: offer(document, spec, hosts, name) for name in names}
        except Exception as error:
            reason = f"Cannot verify the installed combination. {str(error)[:200]}"
    else:
        return {name: {"no_match": True, "reason": "No tested kernel update is available for this cluster."}
                for name in names}
    return {name: {"reason": reason} for name in names}


def reviewed_ids(offer):
    return {key: offer[key] for key in ("source_id", "target_id") if key in offer}
