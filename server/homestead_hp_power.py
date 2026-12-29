"""Admin-only changes to a single HP power toggle. Never accept paths, commands or credentials."""
import re
import shlex

import homestead_hostrun as HOST

SETTINGS = ("PCI Express Power Management", "Runtime Power Management",
            "Extended Idle Power States", "SATA Power Management")


def change(body, read):
    node, setting, old = (body.get(k) for k in ("node", "setting", "old"))
    if (not isinstance(node, str) or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", node)
            or body.get("confirm") != node or body.get("acknowledge") is not True
            or setting not in SETTINGS or old not in ("Enable", "Disable")):
        raise ValueError("Confirm the host and one supported BIOS change.")
    new = "Disable" if old == "Enable" else "Enable"
    if body.get("value") != new:
        raise ValueError("Review the new setting again.")
    host = read("/api/v1/nodes/" + node)
    meta, status = host["metadata"], host["status"]
    boot = status["nodeInfo"].get("bootID")
    if (not boot or boot != body.get("boot_id") or not meta.get("uid") or meta["uid"] != body.get("uid")
            or meta["name"] != node or meta.get("deletionTimestamp") or host["spec"].get("unschedulable")
            or not any(c["type"] == "Ready" and c["status"] == "True" for c in status["conditions"])):
        raise ValueError("The host changed or is unavailable. Reopen Hardware and check again.")
    script = f"""set -eu
test "$(cat /proc/sys/kernel/random/boot_id)" = {shlex.quote(boot)}
cd /sys/class/firmware-attributes/hp-bioscfg
test "$(cat 'authentication/Setup Password/is_enabled')" = 0
test "$(cat authentication/SPM/is_enabled)" = 0
cd {shlex.quote("attributes/" + setting)}
test "$(cat type)" = enumeration
case "$(cat possible_values)" in 'Disable;Enable'|'Enable;Disable') ;; *) exit 1 ;; esac
test "$(cat current_value)" = {old}
printf '%s\\n' {new} > current_value
test "$(cat current_value)" = {new}
echo verified"""
    result = HOST.run(node, script, change="Change HP BIOS power setting", timeout=30)
    if result.exit_code or result.cut or result.stdout.strip() != "verified":
        raise ValueError("Could not confirm the saved BIOS setting. Check the host before trying again.")
    return {"saved": True, "node": node, "setting": setting, "value": new}
