"""Read-only plans from observed platform versions to an already signed combination."""
import heapq
import itertools
from functools import lru_cache

import homestead_combinations as C
import homestead_conditional as GUARDED
import homestead_validation_parts as PARTS


MAX_ROWS = 512
MAX_VERSIONS = 128
MAX_STATES = 512
MAX_INVENTORY = 4096


def _result(status, reason, target_id=None, steps=()):
    return {"status": status, "reason": reason, "target_id": target_id, "steps": list(steps)}


def _no_destination(records, observed, target_id):
    """Explain the first constraint excluding every candidate. Never suggest a downgrade."""
    rows = [r for r in records if not r.get("withdrawn") and (not target_id or r["id"] == target_id)]
    if not rows:
        return "No matching set is available in the signed catalogue."
    rows = [r for r in rows if r["topology"] == observed["topology"] and r["parts"].keys() == observed["parts"].keys()]
    if not rows:
        return "No tested set covers this host layout and the same installed components."
    rows = [r for r in rows if C.host_matches(r["host"], observed["host"])]
    if not rows:
        return "The tested sets require a different operating system, kernel or host setting."
    if not any(r.get("kernel_package_version") == observed["kernel_package_version"] for r in rows):
        return f"No matching test covers the installed kernel package {observed['kernel_package_version']}."
    return "No tested set can be reached with the available forward updates."


def plan(document, observed, versions, next_step, target_id=None, *, custom_parts=None):
    """Plan using an already verified catalogue and the same per-part next_step as Updates.

    A missing upstream list freezes that part. Untested intermediate sets
    require a separate one-time review before any change can start.
    """
    if not isinstance(observed, dict):
        return _result("unavailable", "The complete installed combination could not be observed.")
    try:
        C.check_spec(observed)
    except (ValueError, TypeError):
        return _result("unavailable", "The complete installed combination could not be observed.")
    revision = observed.get("kernel_package_version")
    if observed["topology"] not in ("single-node", C.HA):
        return _result("unavailable", "A managed move requires one host or a three-server high availability cluster.")
    if not C.valid_kernel_package_version(revision):
        return _result("unavailable", "Homestead could not confirm the same running kernel package on every host. Use Check now under Host updates.")
    if not C.available_host(document, observed["host"]):
        return _result("unavailable", "The catalogue flags a problem with the running kernel. Review Host updates before updating the platform.")
    names = tuple(sorted(observed["parts"]))
    if "macvtap" in names and "kubevirt" not in names:
        return _result("unavailable", "The macvtap network requires KubeVirt.")
    if any(part in names and provider not in names for part, (provider, _) in PARTS.NETWORK_PREREQUISITES.items()):
        return _result("unavailable", "A component required by this platform is missing.")
    records = C.rows(document)
    if len(records) > MAX_INVENTORY:
        return _result("unavailable", "The catalogue exceeds the route search limit.")
    start = tuple(observed["parts"][name] for name in names)
    parse = lru_cache(maxsize=2048)(C.parse_version)
    upstream = []
    for name in names:
        source = list(itertools.islice(versions.get(name) or (), MAX_INVENTORY + 1))
        here = parse(observed["parts"][name])
        # next_step uses the upstream order to break ties between equivalent Helm tag spellings.
        forward = list(dict.fromkeys(v for v in source if PARTS.REGISTRY[name].accepts(v)
                                     and (release := parse(v)) and release > here and release[0] == here[0]))
        if len(source) > MAX_INVENTORY or len(forward) > MAX_VERSIONS:
            return _result("unavailable", "The release inventory exceeds the route search limit.")
        upstream.append(forward)

    signed, withdrawn = {}, set()
    for row in records:
        if (row["parts"].keys() != observed["parts"].keys()
                or row["topology"] != observed["topology"]
                or not C.host_matches(row["host"], observed["host"])):
            continue
        state = tuple(row["parts"][name] for name in names)
        if row.get("withdrawn") and row.get("kernel_package_version", revision) == revision:
            withdrawn.add(state)
        elif row.get("kernel_package_version") == revision and C.available(document, row):
            signed[state] = row  # transition() prefers the last matching available record.
    # A low-space failure is not a missing test. Never cross one under the
    # generic consent for untested steps. Only an explicitly scoped target
    # or an independently passing full result can be in the signed graph.
    for row in GUARDED.guarded_steps(document, observed["topology"]):
        if (row["parts"].keys() == observed["parts"].keys() and row["topology"] == observed["topology"]
                and row["kernel_package_version"] == revision and C.host_matches(row["host"], observed["host"])):
            withdrawn.add(tuple(row["parts"][name] for name in names))
    if len(signed) + len(withdrawn) > MAX_ROWS:
        return _result("unavailable", "The catalogue exceeds the route search limit.")
    current = signed.get(start)
    if current and target_id == current["id"]:
        return _result("current", "The installed combination is already tested.", current["id"])
    goals = {state: row for state, row in signed.items() if state != start and (target_id is None or row["id"] == target_id)
             and all(v == start[i] or (v in upstream[i] and parse(v) > parse(start[i])
                     and parse(v)[0] == parse(start[i])[0]) for i, v in enumerate(state))}
    if custom_parts is not None:
        # An explicitly requested Custom goal is never a signed state, even for the last step.
        goal = tuple(custom_parts[name] for name in names)
        if (goal in signed or goal in withdrawn or not all(
                value == start[i] or value in upstream[i] for i, value in enumerate(goal))):
            return _result("unavailable", "Choose available forward updates for managed components.")
        goals = {goal: {"id": target_id}}
    if not goals:
        if current and not target_id:
            return _result("current", "The installed combination is already tested.", current["id"])
        return _result("unavailable", _no_destination(records, observed, target_id))

    # Search only the signed graph first, independent of the budget for hypothetical CI combinations.
    # In the second pass minimize the number of missing tests, then the number of steps.
    for allow_missing in (False, True):
        result = _search(document, observed, names, start, goals, signed, withdrawn, upstream, next_step, parse, allow_missing)
        if result is not None:
            if custom_parts is not None and result["steps"]:
                result.update(status="custom", reason="This destination has no matching test.")
            return result
    return _result("unavailable", "No supported forward steps reach a tested combination.")


def _search(document, observed, names, start, goals, signed, withdrawn, upstream, next_step, parse, allow_missing):
    serial = itertools.count()
    queue = [(0, 0, next(serial), start)]
    costs, parent = {start: (0, 0)}, {}
    while queue:
        missing, hops, _, state = heapq.heappop(queue)
        if (missing, hops) != costs[state]:
            continue
        if state in goals:
            dest = goals[state]
            steps = []
            while state != start:
                previous, index = parent[state]
                row = signed.get(state)
                steps.append({"part": names[index], "from": previous[index], "to": state[index],
                              "combination": row["id"] if row else None,
                              "spec": {**observed, "parts": dict(zip(names, state))}})
                state = previous
            steps.reverse()
            if missing:
                return _result("needs-tests", "The destination passed testing. Review the untested steps before you decide whether to continue.", dest["id"], steps)
            return _result("direct" if hops == 1 else "tested-steps", "Each resulting combination passed testing.", dest["id"], steps)
        reachable = [goal for goal in goals if all(a == b or parse(a) < parse(b) for a, b in zip(state, goal))]
        for i in range(len(names)):
            options = [v for v in upstream[i] if C.supported_step(state[i], v)]
            tested = [v for v in options if (*state[:i], v, *state[i + 1:]) in signed]
            offered = next_step(state[i], tested)
            limits = {goal[i] for goal in reachable}
            if not limits:
                continue
            ceiling = max(map(parse, limits))
            for version in options if allow_missing else ([offered] if offered else []):
                if parse(version) >= ceiling and version not in limits:
                    continue
                candidate = (*state[:i], version, *state[i + 1:])
                known = candidate in signed
                if known and version != offered:
                    continue
                if not known and (candidate in withdrawn or next_step(state[i], [*tested, version]) != version):
                    continue
                if not known and not C.available(document, {**observed, "parts": dict(zip(names, candidate))}):
                    continue
                cost = (missing + int(not known), hops + 1)
                if candidate in costs and costs[candidate] <= cost:
                    continue
                if candidate not in costs and len(costs) >= MAX_STATES:
                    return _result("unavailable", "The route search limit was reached.")
                costs[candidate], parent[candidate] = cost, (state, i)
                heapq.heappush(queue, (*cost, next(serial), candidate))
    return None
