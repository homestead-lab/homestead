"""Read host facts and select a complete, signed installer combination. Shipped inside install.sh."""
import calendar
import json
import platform
import datetime
import re
import subprocess
import sys
import time
from pathlib import Path

import homestead_catalog_signature as SIGNATURE
import homestead_combinations as COMBINATIONS
import homestead_validation_parts as PARTS

LIMIT = 1 << 20
STALE_DAYS = 30     # as homestead_validated
APPARMOR = "kernel.apparmor_restrict_unprivileged_unconfined"


def running_package(abi):
    """A newly installed kernel package cannot attest the running boot until its restart."""
    try:
        if Path("/run/homestead-kernel-restart").exists():
            return ""
        pending = Path("/run/reboot-required.pkgs")
        if pending.exists() and any(p.startswith(("linux-image-", "linux-modules-")) for p in pending.read_text().split()):
            return ""
        result = subprocess.run(["dpkg-query", "-W", "-f=${db:Status-Status} ${Version}", "linux-image-" + abi],
                                capture_output=True, text=True, timeout=5, check=True)
        status, _, version = result.stdout.strip().partition(" ")
        return version if status == "installed" and COMBINATIONS.valid_kernel_package_version(version) else ""
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return ""


def observed_host(document):
    release = platform.freedesktop_os_release()
    machine = platform.machine()
    host = {"os": release["ID"], "release": release["VERSION_ID"],
            "arch": {"x86_64": "amd64", "aarch64": "arm64"}.get(machine, machine),
            "kernel": platform.release(), "sysctls": {}}
    if host["os"] == "ubuntu" and any("kernel_package_version" in row for row in COMBINATIONS.rows(document)):
        host["kernel_package_version"] = running_package(host["kernel"])
    keys = {APPARMOR} if host["os"] == "ubuntu" else set()
    for row in COMBINATIONS.rows(document):
        if set(row["parts"]) <= PARTS.REGISTRY.keys():
            keys.update(row["host"]["sysctls"])
    for key in keys:
        try:
            host["sysctls"][key] = Path("/proc/sys", *key.split(".")).read_text().strip()
        except OSError:
            continue
    return host


def release_request(ref, explicit_ref, requested):
    """A release requested by the caller is a pin. The shipped default identifies the channel."""
    pattern = r"[0-9]+\.[0-9]+\.[0-9]+(?:-dev\.[0-9]+)?"
    release = ref.removeprefix("v")
    pin = requested.removeprefix("v")
    if pin and not re.fullmatch(pattern, pin):
        raise ValueError("HS_VERSION must name an exact Homestead release")
    if ref in ("main", "dev"):
        channel = "stable" if ref == "main" else "dev"
        if pin and ("-dev." in pin) != (channel == "dev"):
            raise ValueError("HS_VERSION and the selected installer ref use different release channels")
    elif re.fullmatch(pattern, release):
        channel = "dev" if "-dev." in release else "stable"
        if explicit_ref:
            if pin and pin != release:
                raise ValueError("HS_VERSION and the selected release ref name different Homestead releases")
            pin = release
    else:
        raise ValueError("Tested installation requires a release tag or the main or dev ref")
    return pin or None, channel


def list_age(generated, now=None):
    """(whole days since the list's date, a line for install.sh or ""). The list
    is republished only when it changes, so an old one only warns ("Warning"),
    and install.sh drops that for a list it has just downloaded: there is no
    newer one. "Clock": this host's clock is behind the list's date."""
    now = time.time() if now is None else now
    age = now - calendar.timegm(time.strptime(generated, "%Y-%m-%dT%H:%M:%SZ"))
    if age < -86400:
        return 0, (f"Clock The tested-versions list is dated {generated[:10]}, later than the clock on this host "
                   f"({time.strftime('%Y-%m-%d', time.gmtime(now))}). Check the clock before going on.")
    days = int(age // 86400)
    if days > STALE_DAYS:
        return days, (f"Warning The tested-versions list is {days} days old, from {generated[:10]}. It may be missing newer test results. "
                      "Check github.com for a newer list.")
    return max(days, 0), ""


def selection(path, parts, topology, homestead, *, channel=None, default_release=None):
    with open(path, "rb") as handle:
        raw = handle.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("Catalogue exceeds the size limit")
    document = json.loads(raw)
    if not SIGNATURE.verify(document, SIGNATURE.PUBLIC_KEY):
        raise ValueError("Catalogue signature does not match Homestead's key")
    datetime.datetime.strptime(document["generated"], "%Y-%m-%dT%H:%M:%SZ")
    COMBINATIONS.check(document)
    host = observed_host(document)
    revision = host.get("kernel_package_version", "")
    match = COMBINATIONS.latest_install(document, parts, host, topology, homestead or default_release, channel=channel,
                                        kernel_package_version=revision)
    if not match and default_release and not homestead:
        # Older attestations only qualify the release that ran the test.
        match = COMBINATIONS.latest_install(document, parts, host, topology, None, channel=channel,
                                            kernel_package_version=revision)
    if not match:
        raise ValueError(f"No signed tested combination matches {host['os']} {host['release']} "
                         f"{host['arch']}, kernel {host['kernel']} (package {revision or 'unconfirmed'}), "
                         f"{topology}, Homestead {homestead or channel + ' channel'} "
                         f"and components {', '.join(parts)}")
    return match, document["generated"]


if __name__ == "__main__":
    try:
        path, topology, ref, explicit_ref, requested, *parts = sys.argv[1:]
        pin, channel = release_request(ref, explicit_ref, requested)
        default = ref.removeprefix("v") if ref not in ("main", "dev") else None
        row, generated = selection(path, parts, topology, pin, channel=channel, default_release=default)
        print("Combination", row["id"])
        print("Homestead", pin or (default if default and row.get("kernel_package_version") else row["homestead"]))
        print("Catalogue", generated)
        days, warning = list_age(generated)
        print("Age", days, "day" if days == 1 else "days")
        if warning:
            print(warning)
        print("Tested", row["tested"])
        print("Evidence", row["install_run"])
        for part in parts:
            print(part, row["parts"][part])
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, AttributeError) as error:
        sys.exit(str(error))
