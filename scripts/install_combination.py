"""Read host facts and select a complete, signed installer combination. Shipped inside install.sh."""
import json
import platform
import datetime
import re
import sys
from pathlib import Path

import homestead_catalog_signature as SIGNATURE
import homestead_combinations as COMBINATIONS
import homestead_validation_parts as PARTS

LIMIT = 1 << 20
APPARMOR = "kernel.apparmor_restrict_unprivileged_unconfined"


def observed_host(document):
    release = platform.freedesktop_os_release()
    machine = platform.machine()
    host = {"os": release["ID"], "release": release["VERSION_ID"],
            "arch": {"x86_64": "amd64", "aarch64": "arm64"}.get(machine, machine),
            "kernel": platform.release(), "sysctls": {}}
    keys = {APPARMOR} if host["os"] == "ubuntu" else set()
    for row in document.get("combinations", []):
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


def selection(path, parts, topology, homestead, *, channel=None):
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
    match = COMBINATIONS.latest_install(document, parts, host, topology, homestead, channel=channel)
    if not match:
        raise ValueError(f"No signed tested combination matches {host['os']} {host['release']} "
                         f"{host['arch']}, kernel {host['kernel']}, {topology}, Homestead {homestead or channel + ' channel'} "
                         f"and components {', '.join(parts)}")
    return match, document["generated"]


if __name__ == "__main__":
    try:
        path, topology, ref, explicit_ref, requested, *parts = sys.argv[1:]
        pin, channel = release_request(ref, explicit_ref, requested)
        row, generated = selection(path, parts, topology, pin, channel=channel)
        print("Combination", row["id"])
        print("Homestead", row["homestead"])
        print("Catalogue", generated)
        print("Tested", row["tested"])
        print("Evidence", row["install_run"])
        for part in parts:
            print(part, row["parts"][part])
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, AttributeError) as error:
        sys.exit(str(error))
