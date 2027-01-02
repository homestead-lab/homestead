"""Which versions of risky updates Homestead has validated (issue #1348,
docs/plans/resilience-and-validated-updates.md, section 5).

A risky update is a kernel and the host packages that change kernel or
confinement behaviour, or a platform part: k3s, RKE2, Longhorn, KubeVirt, CDI.
Homestead's CI runs each new version through its own tests and records the
verdict in a list, validated-versions.json:

- validated: it passed the tests;
- bad: it breaks something, with the reason, what it affects (`affects`) and,
  when there is one, a workaround;
- untested: seen, not yet run. A version the list does not name is untested,
  never validated, as in homestead_upgrade_known.

Host entries are kept per distribution, release and architecture
("ubuntu-26.04-amd64"), platform entries per part. The first validated
distribution is Ubuntu 26.04; on any other, host versions read as untested.

The list is published, signed, as an asset of a standing GitHub release
(validated-versions), apart from Homestead's own releases, so a newly
validated kernel needs no Homestead release. Homestead fetches it twice a day,
checks its Ed25519 signature (homestead_ed25519) against the public key
below, and keeps the newest good copy on its data volume. Offline, or before
the first fetch, it uses the copy built into its image
(homestead_validated_bundled). That copy may be used unsigned, as it came with
the image, except for its tested sets: only a signed list can offer those, so
when a newer built-in copy is unsigned they still come from the downloaded one
(combination_catalog). A list older than STALE_DAYS says so.

New moves, kernel updates and tested installs need a list Homestead has
confirmed in the last STALE_DAYS (require_confirmed). Confirmed is the newer of
the list's own date and the last download that returned it or a newer one: the
list is republished only when it changes, so its date alone grows old in a quiet
month. Past that, an admin can allow going on for STALE_DAYS more (go_on);
automatic updates wait for a confirmed list, and work already running carries on.

The signature covers the document without its "signature" field, as compact
JSON with sorted keys (canonical()). scripts/validated_versions.py signs.
"""
import homestead_catalog_signature as SIGNATURE
import homestead_validation_parts as PARTS

import calendar
import hashlib
from contextlib import contextmanager
import json
import os
import re
import time

import homestead_fetch as FETCH
import homestead_rehearsal_status as REHEARSAL_STATUS
import homestead_shared as SHARED
import homestead_validated_bundled as BUNDLED
import homestead_combinations as COMBINATIONS
import homestead_version as RELEASE_VERSION

URL = "https://github.com/homestead-lab/homestead/releases/download/validated-versions/validated-versions.json"
# The list's public key, hex (made 2026-11-18; its private half is the
# VALIDATED_VERSIONS_KEY Actions secret). Empty, Homestead would use the
# built-in list only and fetch nothing: a list it cannot check is no better
# than none.
PUBLIC_KEY = SIGNATURE.PUBLIC_KEY
EVERY = 12 * 3600
RETRY = 3600        # while the list is not confirmed, so new updates wait no longer than they must
STALE_DAYS = 30
MAX_BYTES = 1 << 20
DEADLINE = 60
STATUSES = ("validated", "bad", "untested")
PLATFORM_PARTS = tuple(PARTS.NAMES)
PART_NAMES = PARTS.NAMES
HOST_KEY = re.compile(r"[a-z]+-[0-9][0-9.]*-(amd64|arm64)")
DATA_DIR = None     # None: homestead_shared's
fetch = None        # a test's fake for FETCH.get_text
clock = None        # a test's fake for time.time, read by confirmation()
# Replicas' clocks and the list's midnight stamps may differ by hours; a clock a
# whole day behind the last confirmation is set wrongly.
CLOCK_SLACK = 86400


def _dir():
    return DATA_DIR or SHARED.DIR


def _cache_path():
    return os.path.join(_dir(), "validated-versions.json")


def _state_path():
    return os.path.join(_dir(), "validated-versions-state.json")


def canonical(document):
    """The bytes the signature covers."""
    return SIGNATURE.canonical(document)


def check(document, *, signing=False):
    """The list's shape, raising ValueError for what is wrong. Returns it."""
    if not isinstance(document, dict):
        raise ValueError("The list is not a JSON object.")
    _when(document.get("generated"))
    for section in ("host", "platform", "platform_addons", "images"):
        if not isinstance(document.get(section, {}), dict):
            raise ValueError(f"The list's {section} section is not an object.")
    for key, entries in (document.get("host") or {}).items():
        if not HOST_KEY.fullmatch(key):
            raise ValueError(f"{key} is not a distribution, release and architecture, like ubuntu-26.04-amd64.")
        _entries(entries, key, ("package", "version"))
    for section in ("platform", "platform_addons"):
        for part, entries in (document.get(section) or {}).items():
            # Older readers can consume known results after a newer publisher adds an add-on.
            # Publishers must know every component they sign.
            if PARTS.section(part) != section or (signing and part not in PLATFORM_PARTS):
                raise ValueError(f"{part} is not a platform part Homestead validates in {section}.")
            _entries(entries, part, ("version",))
    for image, entries in (document.get("images") or {}).items():
        _entries(entries, image, ("version",))
    COMBINATIONS.check(document, signing=signing)
    return document


def _entries(entries, where, required):
    if not isinstance(entries, list):
        raise ValueError(f"The list's entries for {where} are not a list.")
    for entry in entries:
        if not isinstance(entry, dict) or any(not isinstance(entry.get(field), str) or not entry.get(field)
                                              for field in required):
            raise ValueError(f"An entry for {where} has no {' or '.join(required)}.")
        if entry.get("status") not in STATUSES:
            raise ValueError(f"An entry for {where} has status {entry.get('status')!r}; it is one of {', '.join(STATUSES)}.")
        if not isinstance(entry.get("affects", []), list):
            raise ValueError(f"An entry for {where} lists what it affects as something other than a list.")
        if "fixed_in" in entry and (entry.get("status") != "bad" or not RELEASE.fullmatch(str(entry["fixed_in"]))):
            raise ValueError(f"An entry for {where} has an unusable fixed_in. It is {entry['fixed_in']!r}, and it must be "
                             "a release like 2.8.335, on a version known to break something.")


def _when(stamp):
    try:
        return calendar.timegm(time.strptime(str(stamp), "%Y-%m-%dT%H:%M:%SZ"))
    except (TypeError, ValueError):
        raise ValueError("The list has no generated time like 2026-11-18T00:00:00Z.") from None


# {(key, digest of the signed bytes, signature): answer}: the signature check is
# pure-Python Ed25519, and every host's row, OS updates poll and Hosts page build
# asks again for a list that changes twice a day at most. The digest is of the
# exact bytes the signature covers, so a changed list is checked again.
_VERIFIED = {}
_VERIFIED_MAX = 16


def verify(document, public_key=None):
    """Whether the list's signature is the key's (hex)."""
    key = PUBLIC_KEY if public_key is None else public_key
    if not key or not isinstance(document, dict):
        return SIGNATURE.verify(document, key)
    try:
        seen = (key, hashlib.sha256(canonical(document)).hexdigest(), str(document.get("signature") or ""))
    except (TypeError, ValueError):
        return SIGNATURE.verify(document, key)
    if seen not in _VERIFIED:
        if len(_VERIFIED) >= _VERIFIED_MAX:
            _VERIFIED.clear()
        _VERIFIED[seen] = SIGNATURE.verify(document, key)
    return _VERIFIED[seen]


def _load_state():
    try:
        return SHARED.read_json(_state_path(), {})
    except SHARED.Unreadable:
        return {}


def _cached():
    """The downloaded copy, if it is there, well formed and still verifies."""
    try:
        document = SHARED.read_json(_cache_path(), {})
    except SHARED.Unreadable:
        return None
    if not document:
        return None
    try:
        check(document)
    except ValueError:
        return None
    return document if verify(document) else None


def current():
    """(the list in use, where it came from: "downloaded" or "built-in").
    The newer of the two by its generated time; the downloaded one, which is
    signed, when both have the same."""
    built_in = check(BUNDLED.LIST)
    downloaded = _cached()
    if downloaded and _when(downloaded["generated"]) >= _when(built_in["generated"]):
        return downloaded, "downloaded"
    return built_in, "built-in"


def names_sets(document):
    """Whether the list names tested sets, which count only when it is signed."""
    return bool(COMBINATIONS.rows(document) or document.get(COMBINATIONS.CONDITIONAL))


def _worth_keeping(document, have):
    """Whether a fetched, signed list is newer than the one in use (have), or than the
    one the tested sets come from while a newer built-in list is unsigned."""
    if _when(document["generated"]) > _when(have["generated"]):
        return True
    if verify(have):
        return False
    kept = _cached()
    # A later signed list replaces the kept one also when it takes tested sets out.
    return _when(document["generated"]) > _when(kept["generated"]) if kept else names_sets(document)


def tick(now=None):
    """On the leader, from the OS updates loop: fetch the list when it is
    EVERY seconds since the last try, or RETRY while the list is not
    confirmed. Returns a line for the log when something changed, else ""."""
    now = time.time() if now is None else now
    if not PUBLIC_KEY:
        return ""
    state = _load_state()
    waited = now - float(state.get("tried") or 0)
    # A last try later than now was made with a clock that ran ahead: try again.
    if 0 <= waited < RETRY or RETRY <= waited < EVERY and confirmation(now)["ok"]:
        return ""
    state["tried"] = now
    try:
        text = (fetch or FETCH.get_text)(URL, limit=MAX_BYTES, seconds=DEADLINE, timeout=20,
                                         headers={"User-Agent": "Homestead"}, what="the validated-versions list")
        document = check(json.loads(text))
        if not verify(document):
            raise ValueError("Its signature does not match Homestead's key, so it was not used.")
        # An older release recorded only "fetched": it stands in once, not for this download.
        state.setdefault("confirmed", state.get("fetched") or 0)
        if state["confirmed"] > now + CLOCK_SLACK:
            state["confirmed"] = 0      # saved with a clock that ran ahead: it says nothing about when
        state.update(fetched=now, error="")
        # A newly withdrawn set and an upgrade dispatch must use one consistent ordering.
        with POLICY_LOCK.waiting():    # the leader's own download: it waits, a person's request is bounded
            have, _ = current()
            newer = _worth_keeping(document, have)
            if newer:
                SHARED.write_json(_cache_path(), document, indent=1, sort_keys=True)
            # Only once the published list is the one in use: an older copy, or a
            # newer one that could not be saved, confirms nothing.
            if _when(document["generated"]) >= _when(have["generated"]):
                state["confirmed"] = now
        SHARED.write_json(_state_path(), state, indent=1, sort_keys=True)
        return f"validated versions: list of {document['generated']} downloaded" if newer else ""
    except Exception as error:
        state["error"] = str(error)[:300] or type(error).__name__
        SHARED.write_json(_state_path(), state, indent=1, sort_keys=True)
        return f"validated versions: the list could not be downloaded: {state['error']}"


def combination_catalog():
    """Only a signed list can authorize a combined install or upgrade, including offline."""
    document, _ = current()
    if not verify(document):
        # A built-in list without a signature: the downloaded one is older, but signed.
        signed = _cached()
        document = _held_back(signed, document) if signed else {}
    return document if names_sets(document) else {}


def _held_back(signed, unsigned):
    """The signed list, with what a newer unsigned one calls bad or withdraws
    called bad or withdrawn too. So the unsigned list can hold a tested set
    back, never offer one: what the signed list calls bad or withdraws stays so."""
    def name(entry):
        return entry.get("package"), entry["version"].removeprefix("v")
    document = dict(signed)
    for section in ("host", "platform", "platform_addons"):
        document[section] = dict(signed.get(section) or {})
        for key, entries in (unsigned.get(section) or {}).items():
            have = document[section].get(key) or []
            known = {name(e) for e in have if e["status"] == "bad"}
            # A host's bad entries can differ in their workaround, and a set must meet both.
            bad = [e for e in entries if e["status"] == "bad" and (section == "host" or name(e) not in known)]
            names = {name(e) for e in bad}
            document[section][key] = [e for e in have if e["status"] == "bad" or name(e) not in names] + bad
    sections = (*COMBINATIONS.SECTIONS, COMBINATIONS.CONDITIONAL)
    withdrawn = {row.get("id") for section in sections for row in unsigned.get(section) or [] if row.get("withdrawn")}
    for section in sections:
        if section in document:
            document[section] = [{**row, "withdrawn": True} if row.get("id") in withdrawn else row for row in document[section]]
    return document


class NotConfirmed(ValueError):
    """Something new that the list authorizes waits for a confirmed list."""


def _day(stamp):
    return time.strftime("%Y-%m-%d", time.gmtime(stamp))


def _go_on_path():
    return os.path.join(_dir(), "validated-versions-go-on.json")


def confirmation(now=None):
    """When Homestead last confirmed the list in use, and whether that is recent
    enough to start something new on it: {ok, confirmed, age_days, reason,
    can_allow, allowed}. allowed is an admin's permission to go on (go_on), or
    None; can_allow is whether that would start anything: the list built into
    a release that names no tested set authorizes nothing (combination_catalog)."""
    now = (clock or time.time)() if now is None else now
    document, source = current()
    state = _load_state()
    try:
        checked = float(state.get("confirmed", state.get("fetched")) or 0)
    except (TypeError, ValueError):
        checked = 0.0
    confirmed = max(_when(document["generated"]), checked)
    age = now - confirmed
    found = {"ok": True, "confirmed": confirmed, "age_days": max(0, int(age // 86400)), "reason": "",
             "can_allow": True, "allowed": None}
    if age < -CLOCK_SLACK:
        found.update(ok=False, reason=f"The clock here reads {_day(now)}, before the tested-versions list was last confirmed. "
                                      f"That was on {_day(confirmed)}. Check the clock on the hosts, and that Homestead can "
                                      "reach github.com. It tries every hour.")
    elif age > STALE_DAYS * 86400:
        found.update(ok=False, reason=f"Homestead last confirmed its tested-versions list {found['age_days']} days ago, "
                                      f"on {_day(confirmed)}. The clock here reads {_day(now)}. The list may be missing "
                                      "newer test results. Check that Homestead can reach github.com. It tries every hour.")
    if not found["ok"] and source == "built-in" and not combination_catalog():
        found.update(can_allow=False, reason="Tested updates wait until Homestead has downloaded its tested-versions list. "
                                             "The list built into this release names no tested sets. Check that Homestead can "
                                             "reach github.com. It tries every hour. Custom versions do not need the list.")
    elif not found["ok"]:
        try:
            saved = SHARED.read_json(_go_on_path(), {})
        except SHARED.Unreadable:
            saved = {}
        given = saved.get("at") if isinstance(saved, dict) else None
        if (isinstance(given, (int, float)) and saved.get("confirmed") == confirmed
                and 0 <= now - given <= STALE_DAYS * 86400):
            found["allowed"] = {"by": str(saved.get("by") or ""), "at": given, "until": given + STALE_DAYS * 86400}
    return found


def require_confirmed(*, automatic=False, now=None):
    """Before a new move, kernel update or tested install: refuse with the reason
    when the list is not confirmed, unless an admin allowed going on. Automatic
    updates wait for a confirmed list whatever an admin allowed."""
    found = confirmation(now)
    if found["ok"] or (found["allowed"] and not automatic):
        return found
    raise NotConfirmed(found["reason"] + (" Automatic updates wait until it is confirmed." if automatic else
                                          " An admin can allow new updates with this list in Settings > Updates."
                                          if found["can_allow"] else ""))


def go_on(body, who, now=None):
    """An admin allows (go_on true) or stops allowing new updates with the list
    shown in Settings ("confirmed", as summary() gave it)."""
    if (not isinstance(body, dict) or set(body) != {"go_on", "confirmed"} or type(body["go_on"]) is not bool
            or isinstance(body["confirmed"], bool) or not isinstance(body["confirmed"], (int, float))):
        raise ValueError("Choose whether to allow new updates with this tested-versions list.")
    now = (clock or time.time)() if now is None else now
    with POLICY_LOCK:
        if body["go_on"]:
            found = confirmation(now)
            if found["ok"]:
                raise ValueError("The tested-versions list is confirmed, so nothing needs allowing. Refresh Settings.")
            if not found["can_allow"]:
                raise ValueError(found["reason"])
            if body["confirmed"] != found["confirmed"]:
                raise ValueError("The tested-versions list changed since it was shown. Refresh Settings.")
            SHARED.write_json(_go_on_path(), {"confirmed": found["confirmed"], "at": now, "by": str(who or "")[:100]},
                              indent=1, sort_keys=True)
        else:
            try:
                os.remove(_go_on_path())
            except FileNotFoundError:
                pass
        import homestead_routes
        homestead_routes.forget("components")
    import homestead_audit as AUDIT_LOG
    AUDIT_LOG.note(outcome="old-list-allowed" if body["go_on"] else "old-list-withdrawn")
    return {**summary(now), **preferences()}


def summary(now=None):
    """What Settings shows about the list."""
    import homestead_conditional as guarded
    now = (clock or time.time)() if now is None else now
    document, source = current()
    sets = combination_catalog()
    state = _load_state()
    age = now - _when(document["generated"])
    return {"generated": document["generated"], "source": source, "stale": age > STALE_DAYS * 86400,
            "confirmation": confirmation(now),
            "age_days": int(age // 86400), "signed": bool(PUBLIC_KEY), "fetched": state.get("fetched"),
            "error": state.get("error", ""), "first_tier": BUNDLED.FIRST_TIER,
            "rehearsal": REHEARSAL_STATUS.summary(_dir()),
            # The list the tested sets come from: not always the one above (combination_catalog).
            "combinations_generated": sets.get("generated"),
            "combinations": [row for row in [*COMBINATIONS.rows(sets), *guarded.validated(sets)]
                             if COMBINATIONS.available(sets, row)],
            "platform_results": {label: (document.get(PARTS.section(part)) or {}).get(part, [])
                                 for part, label in PART_NAMES.items()}}


RELEASE = re.compile(r"\d+\.\d+\.\d+(?:-dev\.\d+)?")


def _release_key(release):
    """2.8.335-dev.14 < 2.8.335-dev.15 < 2.8.335 < 2.8.336-dev.1."""
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:-dev\.(\d+))?", str(release or "").lstrip("v"))
    if not match:
        return None
    major, minor, patch, dev = match.groups()
    return (int(major), int(minor), int(patch), int(dev) if dev is not None else float("inf"))


def fixed(entry, facts=None):
    """Whether this release copes with a version the list marks bad: the
    entry names fixed_in, the first release that applies its workaround by
    itself, and this release is that one or later. With a host's facts, its
    workaround must also be in place there (a kernel setting it reads), so a
    host is not called fine before Homestead has set it."""
    if (entry or {}).get("status") != "bad" or not entry.get("fixed_in"):
        return False
    since, here = _release_key(entry["fixed_in"]), _release_key(RELEASE_VERSION.VERSION)
    if since is None or here is None or here < since:
        return False
    wanted = ((entry.get("workaround") or {}).get("sysctl") or {})
    if facts is None or not wanted:
        return True
    have = (facts or {}).get("sysctl") or {}
    return all(str(have.get(name)) == str(value) for name, value in wanted.items())


# What a host must do for each feature a list entry can say it breaks: a
# version that breaks only what a host does not use does not matter there
# (issue #1348, section 5.3). A feature not listed here always counts as used.
FEATURE_USED = {"kubevirt": "runs_vms"}


def unused(entry, facts=None):
    """Whether a bad entry breaks only features this host does not use: each
    one it affects is known, and the host's facts say plainly that it does not
    use it (runs_vms False, not merely unknown)."""
    affects = set((entry or {}).get("affects") or [])
    if (entry or {}).get("status") != "bad" or not affects or facts is None:
        return False
    return all(feature in FEATURE_USED and (facts or {}).get(FEATURE_USED[feature]) is False for feature in affects)


def platform_entry(document, part, version):
    """Prefer an exact catalog version. Permit an optional leading v only for a unique match."""
    entries = (document.get(PARTS.section(part)) or {}).get(part) or []
    exact = [entry for entry in entries if entry["version"] == version]
    candidates = exact or [entry for entry in entries if entry["version"].removeprefix("v") == version.removeprefix("v")]
    return candidates[0] if len(candidates) == 1 else {"version": version, "status": "untested"}


def status(kind, key, version, package=None, facts=None):
    """A version's status and its entry: kind "host" (key: ubuntu-26.04-amd64,
    with package) or "platform" (key: k3s, longhorn...), or "images". Untested
    when the list does not name it, and for a host on a distribution outside
    the validated tier. A bad version this release copes with (fixed), or
    one that breaks only what this host does not use (unused, with its
    facts), is validated, with "was" saying it is bad elsewhere."""
    document, _ = current()
    entries = [platform_entry(document, key, version)] if kind == "platform" else (document.get(kind) or {}).get(key) or []
    for entry in entries:
        if (kind == "platform" or entry.get("version") == version) and (package is None or entry.get("package") == package):
            if fixed(entry, facts):
                return {**entry, "status": "validated", "was": "bad"}
            if unused(entry, facts):
                return {**entry, "status": "validated", "was": "bad", "unaffected": True}
            return {"status": entry["status"], **entry}
    return {"status": "untested", "version": version, **({"package": package} if package else {})}


def validated_tier(key):
    """Whether host versions are validated on this distribution at all."""
    return key in BUNDLED.FIRST_TIER


# ------------------------------------------------------------------ settings
POLICIES = {"validated": {"platform": "validated", "host": "validated"},
            "custom": {"platform": "custom", "host": "any"}}


def _settings_path():
    return os.path.join(_dir(), "validated-versions-settings.json")


# A platform step or a kernel-hold round can hold it for minutes: a request waits
# 10 s for it, on this replica as on another, then says what is in the way.
POLICY_LOCK = SHARED.SharedLock("platform-update-policy", strict=True, directory=_dir, bounded=True,
                                busy="Another platform or kernel change is running. Try again in a minute.",
                                busy_retried="Another platform or kernel change is running")


def require_idle_platform(jobs, terminal):
    if any((j.get("kind") == "platform-upgrade" or (j.get("ref") or {}).get("platform_part")
            or (j.get("ref") or {}).get("platform_addon")) and
           j.get("status") not in terminal for j in jobs):
        raise ValueError("Wait for the current platform upgrade or chart change to finish before starting another.")


def addon_install_blocked():
    if settings()["platform"] == "custom":
        return ""
    return ("Homestead has no signed test for adding these components to an existing cluster. "
            "To proceed with an untested combination, choose Custom versions in Settings > Updates.")


@contextmanager
def addon_change(operations, *, repair=False):
    with POLICY_LOCK:
        if not repair:
            reason = addon_install_blocked()
            if reason:
                raise ValueError(reason)
        require_idle_platform(operations.stored(), operations.TERMINAL)
        yield


def settings():
    """Only an explicit, consistent opt-out may enable custom versions on both layers."""
    path = _settings_path()
    try:
        saved = SHARED.read_json(path, {})
        if saved in POLICIES.values():
            return saved
        # Keep older replicas on the same safe policy during a rolling update.
        # A simultaneous admin choice wins over this first-read migration.
        with POLICY_LOCK:
            latest = SHARED.read_json(path, {})
            if latest in POLICIES.values():
                return latest
            SHARED.write_json(path, POLICIES["validated"], indent=1, sort_keys=True)
    except (SHARED.Unreadable, OSError):
        pass
    return dict(POLICIES["validated"])


def strategy(policy=None):
    """Older replicas still read the original two-field permission file."""
    if (policy or settings()) != POLICIES["custom"]:
        return "validated"
    try:
        if SHARED.read_json(os.path.join(_dir(), "cluster-upgrade-strategy.json"), {}) == {"strategy": "latest"}:
            return "latest"
    except (SHARED.Unreadable, OSError):
        pass
    return "custom"


def preferences():
    # A page read takes no lock: both files are written by atomic replace
    # (SHARED.write_json), so it neither waits for a platform step nor fails.
    policy = settings()
    return {"settings": policy, "strategy": strategy(policy)}


def save_settings(body):
    if isinstance(body, dict) and set(body) == {"policy"} and isinstance(body["policy"], str):
        chosen = POLICIES.get("custom" if body["policy"] == "latest" else body["policy"])
    else:
        chosen = next((pair for pair in POLICIES.values() if pair == body), None)
    if not chosen:
        raise ValueError("Choose one update policy for the kernel and platform. Select Validated only, Latest stable or Custom.")
    with POLICY_LOCK:
        selected = "latest" if body.get("policy") == "latest" else chosen["platform"]
        SHARED.write_json(os.path.join(_dir(), "cluster-upgrade-strategy.json"), {"strategy": selected}, indent=1)
        SHARED.write_json(_settings_path(), chosen, indent=1, sort_keys=True)
        import homestead_routes
        homestead_routes.forget("components")
    return {**summary(), "settings": chosen, "strategy": selected}


# ------------------------------------------------------------------ platform
def platform_offer(part, installed, available, next_step, parse, *, document=None, combinations=None, spec=None,
                   mode=None, unavailable=""):
    """Match the resulting full set to signed workload evidence. Both modes hold known-bad targets."""
    if document is None:
        document, _ = current()
    mode = mode or settings()["platform"]
    here = parse(installed)
    newer = [v for v in available if here and parse(v) and parse(v) > here]
    allowed, held = [], []
    known_bad = {e["version"].removeprefix("v"): e for e in document.get(PARTS.section(part), {}).get(part, [])
                 if e["status"] == "bad"}
    for version in newer:
        entry = known_bad.get(version.removeprefix("v"))
        if entry:
            held.append({"version": version, "status": "bad", "reason": entry.get("reason") or "A known issue affects this release."})
        elif mode == "custom" or (spec and combinations and COMBINATIONS.transition(combinations, spec, part, version)):
            allowed.append(version)
        else:
            held.append({"version": version, "status": "untested", "reason": "No signed tested combination matches this update on this cluster."})
    target = next_step(installed, allowed)
    note = ""
    if not target and newer:
        if mode != "custom" and any(row["status"] == "untested" for row in held):
            note = unavailable or "No signed tested combination matches this update on this cluster."
        elif held:
            note = next((row["reason"] for row in held if row["status"] == "bad"), "")
    return target, held, note


# ------------------------------------------------------------------ hosts
ARCH = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}


def host_key(facts):
    """ubuntu-26.04-amd64 for a host's OS facts (homestead_host_os), or ""."""
    arch = ARCH.get(str((facts or {}).get("arch") or ""))
    os_id, version = str((facts or {}).get("id") or ""), str((facts or {}).get("version") or "")
    return f"{os_id}-{version}-{arch}" if os_id and version and arch else ""


def kernel_status(facts):
    """The running kernel's status on the list, for the Host OS card and
    alerts: validated, bad or untested, or not-covered off the validated tier."""
    key, kernel = host_key(facts), str((facts or {}).get("kernel") or "")
    if not kernel:
        return {"status": "unknown"}
    if not validated_tier(key):
        return {"status": "not-covered", "kernel": kernel, "key": key}
    package, version = f"linux-image-{kernel}", str((facts or {}).get("kernel_package_version") or "")
    if not version:
        return {"status": "unknown", "kernel": kernel, "key": key}
    found = status("host", key, version, package, facts=facts)
    return {**found, "kernel": kernel, "key": key, "mode": settings()["host"]}


def kernel_alert(node, facts, href):
    """An alert condition for a host running a bad kernel, or None."""
    found = kernel_status(facts)
    if found["status"] != "bad":
        return None
    names = {"kubevirt": "KubeVirt VMs", "longhorn": "Longhorn volumes", "homestead": "Homestead"}
    affects = ", ".join(names.get(a, a) for a in found.get("affects") or []) or "Homestead"
    workaround = found.get("workaround") or {}
    fix = (" Homestead applies its workaround on hosts that need it." if workaround.get("sysctl") else "")
    return {"key": f"validated:{node}:kernel", "category": "updates", "severity": "degraded",
            "title": f"{node} runs kernel {found['kernel']}, which breaks {affects}",
            "resolved": f"{node} no longer runs kernel {found['kernel']}",
            "body": f"{found.get('reason') or 'Homestead found this kernel breaks something.'}.{fix} "
                    "Open this host’s operating system settings to review its recovery options.", "href": href,
            "signals": {"bad_kernel": 1}}


ROUTES = {
    ("GET", "/api/updates/validated"): ("viewer", lambda request: {**summary(), **preferences()}),
    ("POST", "/api/updates/validated/settings"): ("admin", lambda request: go_on(request.body, request.user)
                                                  if isinstance(request.body, dict) and "go_on" in request.body
                                                  else save_settings(request.body)),
}
