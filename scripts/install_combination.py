"""Read host facts and select a complete, signed installer combination. Shipped inside install.sh."""
import json
import platform
import datetime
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


def selection(path, parts, topology, homestead):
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
    match = COMBINATIONS.latest_install(document, parts, host, topology, homestead)
    if not match:
        raise ValueError(f"No signed tested combination matches {host['os']} {host['release']} "
                         f"{host['arch']}, kernel {host['kernel']}, {topology}, Homestead {homestead} "
                         f"and components {', '.join(parts)}")
    return match, document["generated"]


if __name__ == "__main__":
    try:
        path, topology, homestead, *parts = sys.argv[1:]
        row, generated = selection(path, parts, topology, homestead)
        print("Combination", row["id"])
        print("Catalogue", generated)
        print("Tested", row["tested"])
        print("Evidence", row["install_run"])
        for part in parts:
            print(part, row["parts"][part])
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, AttributeError) as error:
        sys.exit(str(error))
