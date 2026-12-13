"""Publish public check names from a failed release rehearsal without copying guest output or secrets."""
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "server"))
from homestead_rehearsal_status import CHECKS, recovery_explanation, workload_profile


def normal_result(receipt):
    """Describe a verified normal boot on a failed install. Never issue an attestation."""
    if (receipt.get("phase") != "fresh" or receipt.get("build") != "release"
            or "control" in receipt or "pressure/disk-pressure-restart" not in failed_checks(receipt)):
        return None
    import tested_combinations as ci
    try:
        trial = receipt["trial"]
        if trial.get("kind") != "install" or trial.get("source") is not None:
            return None
        target, guest = trial["target"], receipt["guests"]["smoke"]
        ci.supported(target)
        ci._guest_stages(guest, trial, "fresh", "smoke")
        ci._guest_checks(guest, target, "smoke")
        version = ci.kernel_package_version([receipt], prefixes=("smoke",))
        if not version or version != trial["kernel_package_version"]:
            return None
        return workload_profile({**target, "kernel_package_version": version})
    except (ValueError, TypeError, AttributeError, KeyError):
        return None


def failed_checks(receipt):
    messages = []
    for name, guest in receipt.get("guests", {}).items():
        if name not in ("smoke", "pressure"):
            continue
        for row in guest.get("checks", []):
            check = row.get("check")
            if check in CHECKS and row.get("passed") is False and not row.get("blocked_by"):
                messages.append(f"{name}/{check}")
        if guest.get("error"):
            if "before" not in guest:
                stage = "starting-stack"
            elif receipt.get("phase") == "upgrade" and "before_upgrade" not in guest:
                stage = "original-data"
            elif receipt.get("phase") == "upgrade" and "operation" not in guest:
                stage = "upgrade-operation"
            elif receipt.get("phase") == "upgrade" and "after_upgrade" not in guest:
                stage = "upgraded-data"
            elif "after" not in guest:
                stage = "target-versions"
            else:
                stage = "restart-checks"
            messages.append(f"{name}/{stage}")
    return sorted(messages, key=lambda code: code not in ("pressure/disk-pressure-restart", "pressure/pressure-relief"))[:3]


def recovery_code(receipt):
    checks = receipt.get("guests", {}).get("pressure", {}).get("checks", [])
    row = next((r for r in checks if r.get("check") == "pressure-relief"), None)
    if row is None:
        return ""
    if "restored_free_space_floor" not in row:
        return "floor"
    seconds = row.get("elapsed_seconds")
    if type(seconds) is not int or not 0 <= seconds <= 99999:
        return ""
    verified = [mode for mode in ("rwo", "rwx") if row.get("volumes", {}).get(mode, {}).get("verified") is True]
    outcome = "both" if len(verified) == 2 else next(iter(verified), "neither")
    return f"{outcome}/{seconds}"


if __name__ == "__main__":
    path = pathlib.Path(sys.argv[1])
    if path.is_file() and path.stat().st_size <= 2 << 20:
        receipt = json.loads(path.read_bytes())
        if profile := normal_result(receipt):
            print("::notice title=Homestead workload checks::" + json.dumps(profile, separators=(",", ":")))
            if summary := os.getenv("GITHUB_STEP_SUMMARY"):
                with open(summary, "a", encoding="utf-8") as out:
                    print("Workloads and restart passed under normal disk conditions. The low-space restart failed. "
                          "This set remains ineligible for validated updates.", file=out)
        if code := recovery_code(receipt):
            print(f"::notice title=Homestead volume recovery::{code}")
            if summary := os.getenv("GITHUB_STEP_SUMMARY"):
                with open(summary, "a", encoding="utf-8") as out:
                    print(recovery_explanation(code), file=out)
        for message in failed_checks(receipt):
            print(f"::error title=Homestead rehearsal::{message}")
