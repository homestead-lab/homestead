"""Publish public check names from a failed release rehearsal without copying guest output or secrets."""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "server"))
from homestead_rehearsal_status import CHECKS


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
    return messages[:3]


if __name__ == "__main__":
    path = pathlib.Path(sys.argv[1])
    if path.is_file() and path.stat().st_size <= 2 << 20:
        for message in failed_checks(json.loads(path.read_bytes())):
            print(f"::error title=Homestead rehearsal::{message}")
