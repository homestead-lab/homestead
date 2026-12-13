"""Keep automatic Ubuntu kernel changes on the signed cluster upgrade path."""
import os
import re
import time

import homestead_hostrun as HOSTRUN
import homestead_kernel_combination as KERNEL_COMBINATION
import homestead_shared as SHARED
import homestead_validated as VALIDATED

hostrun = None
DATA_DIR = None     # None: homestead_shared's
HELD = re.compile(r"linux-(generic|virtual|image-generic|image-virtual|headers-generic|headers-virtual)(-hwe-[0-9.]+)?")
LEGACY_HOLDS = {"apparmor", "linux-firmware"}
GRUB_FILE = "/etc/default/grub.d/90-homestead-kernel.cfg"
APT_FILTER = "/etc/apt/apt.conf.d/91-homestead-tested-kernel"
ABI = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+-[0-9]+-[a-z0-9]+")


def bind(_hostrun, data_dir=None):
    global hostrun, DATA_DIR
    hostrun, DATA_DIR = _hostrun, data_dir


def _path():
    return os.path.join(DATA_DIR or SHARED.DIR, "kernel-holds.json")


def _load():
    try:
        return SHARED.read_json(_path(), {})
    except SHARED.Unreadable:
        return None


def applies(facts):
    return (facts or {}).get("package_manager") == "apt" and VALIDATED.validated_tier(VALIDATED.host_key(facts))


def _version_key(version):
    """A Debian version like 7.0.0-43.43 as numbers, for comparing kernels."""
    return tuple(int(part) for part in re.findall(r"\d+", str(version or "")))


def _validated(facts):
    """The validated kernel entries for this host's distribution, newest first."""
    document, _ = VALIDATED.current()
    entries = (document.get("host") or {}).get(VALIDATED.host_key(facts)) or []
    # A kernel the list marks bad that this release copes with counts as
    # validated: Homestead sets its workaround on the host by itself.
    # So does one that breaks only what this host does not use (VMs, on a host that runs none).
    rows = [e for e in entries if (e.get("status") == "validated" or VALIDATED.fixed(e, facts) or VALIDATED.unused(e, facts))
            and str(e.get("package", "")).startswith("linux-image-")]
    return sorted(rows, key=lambda e: _version_key(e["version"]), reverse=True)


def installed(facts):
    """{package: version} of the kernel images installed on the host."""
    return dict(item.split("=", 1) for item in (facts or {}).get("kernels") or []
                if "=" in item and item.startswith("linux-image-"))


def fallback(facts, offer=None):
    """The newest validated kernel installed on the host, as its uname -r, or ""."""
    have = installed(facts)
    if VALIDATED.settings()["host"] == "validated":
        candidate = offer or {}
        abi = candidate.get("kernel")
        return abi if abi and have.get("linux-image-" + abi) == candidate["version"] else ""
    return custom_fallback(facts)


def custom_fallback(facts):
    """An installed alternative with standalone kernel evidence, for explicit recovery in Custom."""
    have = installed(facts)
    for entry in _validated(facts):
        abi = entry["package"][len("linux-image-"):]
        if abi != facts.get("kernel") and have.get(entry["package"]) == entry["version"]:
            return abi
    return ""


def install_command(facts, offer, *, once=False):
    """Stage the exact image and select its boot entry after the live combination check."""
    if not offer.get("kernel") or not applies(facts):
        return ""
    abi, version = offer["kernel"], offer["version"]
    if not ABI.fullmatch(abi) or not VALIDATED.COMBINATIONS.valid_kernel_package_version(version):
        raise ValueError("The tested kernel package is invalid.")
    packages = [f"linux-image-{abi}={version}", f"linux-modules-{abi}={version}"]
    for family in ("linux-headers-", "linux-modules-extra-"):
        if any(item.startswith(family) for item in facts.get("kernels", [])):
            packages.append(f"{family}{abi}={version}")
    select = ('reply=$(\n' + boot_script(abi, rolling=True, once=once) + '\n) && case "$reply" in "SET "*) '
              'touch /run/homestead-kernel-restart ;; *) echo "Cannot select tested boot entry: $reply"; exit 1 ;; esac')
    # Custom mode leaves future kernel selection to the host. Wait for any
    # previous policy hold to clear before installing a new image.
    guard = (f"test ! -e {GRUB_FILE} && command -v grub-reboot >/dev/null && " if once else "")
    return (guard + "DEBIAN_FRONTEND=noninteractive apt-get --no-remove -y -o DPkg::Lock::Timeout=300 "
            "-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold install " + " ".join(packages)
            + " && " + select)


def _hold_script(release=()):
    names = " ".join(sorted(set(release) & LEGACY_HOLDS))
    unhold = f"apt-mark unhold {names} >/dev/null\n" if names else ""
    return (f"set -eu\nF=$(mktemp {APT_FILTER}.XXXXXX)\n"
            "printf '%s\\n' 'Unattended-Upgrade::Package-Blacklist { \"^linux-(image|modules|headers|generic|virtual)-?\"; "
            "\"^linux-(signed|restricted-modules)\"; \"^rke2($|-)\"; \"^k3s$\"; };' > \"$F\"\n"
            f"chmod 644 \"$F\" && mv \"$F\" {APT_FILTER}\n"
            f"{unhold}P=$(dpkg-query -W -f='${{Package}} ${{db:Status-Status}}\\n' | awk '$2==\"installed\" {{print $1}}' "
            f"| grep -Ex '{HELD.pattern}' || true)\nif [ -n \"$P\" ]; then apt-mark hold $P >/dev/null; fi\necho \"HELD $P\"")


def _release_script(packages):
    names = " ".join(p for p in packages if HELD.fullmatch(p) or p in LEGACY_HOLDS)
    unhold = f"apt-mark unhold {names} >/dev/null && " if names else ""
    # Restore normal GRUB selection only for a file written by an automatic rolling update.
    grub = (f"if grep -qs '^# Homestead: rolling kernel ' {GRUB_FILE}; then "
            f"rm -f {GRUB_FILE} && update-grub >/dev/null; fi")
    return f"{unhold}rm -f {APT_FILTER} && {grub} && echo RELEASED"


def _run(node, script, change):
    import homestead_host_os as HOST_OS
    return (hostrun or HOST_OS.hostrun).run(node, script, timeout=60, change=change)


# A host whose hold or release failed, {node: {"wait", "at"}}: tried again once
# its wait has passed, the wait doubling from RETRY up to RETRY_MAX. In memory,
# per replica, as homestead_host_os's failed reads are.
_FAILED = {}
RETRY = 60
RETRY_MAX = 30 * 60


def _ready_nodes():
    import homestead_host_os as HOST_OS
    return set(HOST_OS._ready_hosts())


def tick(hosts, now=None):
    """Apply the current policy one host at a time, serialized with upgrade dispatch.
    Only Ready hosts of this cluster: a host that is down, or was removed but still
    has stored facts, would cost a helper pod that never starts, a minute's wait
    and an error. A host that fails is said, waits, and does not stop the others."""
    now = time.time() if now is None else now
    changed = {}
    try:
        ready = _ready_nodes()
    except Exception as error:
        print(f"OS updates: kernel holds: the node list could not be read: {str(error)[:160]}", flush=True)
        return changed
    for node in list(_FAILED):
        if node not in ready:
            _FAILED.pop(node)
    for node, facts in sorted((hosts or {}).items()):
        if facts.get("package_manager") != "apt" or node not in ready:
            continue
        failed = _FAILED.get(node)
        if failed and 0 <= now - failed["at"] < failed["wait"]:
            continue
        try:
            VALIDATED.POLICY_LOCK.__enter__()
        except TimeoutError:
            break    # a platform change holds it: the next round, not a failure of this host
        try:
            detail = _reconcile(node, facts, now)
        except HOSTRUN.Busy:
            continue
        except Exception as error:
            wait = min(RETRY_MAX, 2 * failed["wait"]) if failed else RETRY
            _FAILED[node] = {"wait": wait, "at": now}
            print(f"OS updates: {node}: kernel packages could not be held or let go: "
                  f"{' '.join(str(getattr(error, 'whole', error)).split())[:200]}", flush=True)
            continue
        finally:
            VALIDATED.POLICY_LOCK.__exit__(None, None, None)
        _FAILED.pop(node, None)
        if detail:
            changed[node] = detail
    return changed


def _reconcile(node, facts, now):
    state = _load()
    if state is None:
        return ""
    record = state.get(node) or {}
    ours, held = set(record.get("packages") or []), set(facts.get("held") or [])
    read_since = float(facts.get("at") or 0) > float(record.get("at") or 0)
    released = record.get("released", False)
    if VALIDATED.settings()["host"] == "validated":
        obsolete = ours & LEGACY_HOLDS
        if record and not released and not obsolete and (not read_since or (facts.get("kernel_filter") and ours <= held)):
            return ""
        out, _ = _run(node, _hold_script(obsolete), f"Hold kernel packages on {node} to validated versions")
        words = out.split()
        if not words or words[0] != "HELD":
            raise ValueError(f"Homestead could not hold {node}'s kernel packages: {out[-160:]}")
        made = set(words[1:]) - held
        state[node] = {"packages": sorted((ours | made) - LEGACY_HOLDS), "at": now}
        detail = f"held {', '.join(words[1:]) or 'nothing (no kernel packages installed)'}"
    else:
        if released and not read_since:
            return ""
        if not ours and not facts.get("kernel_filter") and (not record or released):
            return ""
        out, _ = _run(node, _release_script(sorted(ours)), f"Let go of the kernel package holds on {node}")
        if "RELEASED" not in out:
            raise ValueError(f"Homestead could not release {node}'s kernel packages: {out[-160:]}")
        # Facts can be hours older than this command. Avoid repeatedly taking
        # the host lease to remove a filter already removed by this worker.
        state[node] = {"released": True, "at": now}
        detail = f"released {', '.join(sorted(ours)) or 'kernel filter'}"
    SHARED.write_json(_path(), state, indent=1, sort_keys=True)
    return detail


def boot_script(abi, *, rolling=False, once=False):
    """GRUB's default set to this kernel's entry under Advanced options, by the
    entry ids grub.cfg gives them."""
    if not ABI.fullmatch(abi):
        raise ValueError(f"{abi} is not a kernel release like 7.0.0-38-generic.")
    label = "rolling kernel" if rolling else "boot the last validated kernel"
    entries = f"""G=/boot/grub/grub.cfg
[ -r "$G" ] && command -v update-grub >/dev/null || {{ echo "NOGRUB"; exit 0; }}
SUB=$(grep -o "^submenu .*\\$menuentry_id_option '[^']*'" "$G" | head -n 1 | sed -E "s/.*'([^']*)'$/\\1/")
ENT=$(grep -o "\\$menuentry_id_option 'gnulinux-{abi}-advanced-[^']*'" "$G" | head -n 1 | sed -E "s/.*'([^']*)'$/\\1/")
[ -n "$SUB" ] && [ -n "$ENT" ] || {{ echo "NOENTRY"; exit 0; }}
"""
    if once:
        return entries + 'grub-reboot "$SUB>$ENT" && echo "SET $ENT" || echo "FAILED"\n'
    return entries + f"""
mkdir -p /etc/default/grub.d
printf '# Homestead: {label} ({abi}).\\nGRUB_DEFAULT="%s>%s"\\n' "$SUB" "$ENT" > {GRUB_FILE}
update-grub >/dev/null 2>&1 && touch /run/homestead-kernel-restart && echo "SET $ENT" || echo "FAILED"
"""


def boot_validated(body):
    with VALIDATED.POLICY_LOCK:
        return _boot_validated(body)


def _boot_validated(body):
    """Point the host's boot at the newest validated kernel installed on it.
    The restart itself is the normal one, reviewed by the person."""
    import homestead_host_os as HOST_OS
    node = str((body or {}).get("node") or "")
    mode = "validated" if VALIDATED.settings()["host"] == "validated" else "custom"
    if mode != body.get("mode"):
        raise ValueError("The kernel recovery policy changed. Review the boot choice again.")
    if mode == "validated":
        VALIDATED.require_idle_platform(HOST_OS.OPS.stored(), HOST_OS.OPS.TERMINAL)
    facts = HOST_OS.read(node)
    if not facts:
        raise ValueError(f"Homestead has not read {node}'s operating system yet.")
    offer = KERNEL_COMBINATION.updates([node], live=True).get(node, {})
    abi = fallback(facts, offer)
    if not abi:
        raise ValueError(f"{node} has no eligible alternative kernel installed to boot.")
    if abi != body.get("kernel"):
        raise ValueError("The installed kernel choice changed. Review the boot choice again.")
    out, err = (hostrun or HOST_OS.hostrun).run(node, boot_script(abi), timeout=120, change=f"Boot {node} on kernel {abi} next")
    word = (out.split() or [""])[0]
    if word == "NOGRUB":
        raise ValueError(f"{node} does not boot with GRUB, so Homestead cannot choose its kernel. Choose it at the host's boot menu.")
    if word == "NOENTRY":
        raise ValueError(f"GRUB on {node} lists no entry for {abi}.")
    if word != "SET":
        raise ValueError(f"Homestead could not set {node}'s boot kernel: {(err or out)[-200:]}")
    return {"ok": True, "node": node, "kernel": abi, "at": int(time.time()),
            "detail": f"{node} boots on {abi} at its next restart. Restart it now to switch."}


ROUTES = {
    ("POST", "/api/node/kernel/boot-validated"): ("admin", lambda request: boot_validated(request.body)),
}
