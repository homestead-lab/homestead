"""Admin-only changes to a single HP power setting. Never accept paths or commands."""
import re
import shlex

import homestead_hostrun as HOST

TOGGLE = ("Disable", "Enable")
SETTINGS = ("PCI Express Power Management", "Runtime Power Management",
            "Extended Idle Power States", "SATA Power Management", "Turbo-boost",
            "Fast Boot", "S5 Maximum Power Savings")
READ_ONLY = ("Hyperthreading", "Virtualization Technology (VTx)",
             "Virtualization Technology for Directed I!O (VTd)")
OPTIONS = {**dict.fromkeys(SETTINGS + READ_ONLY, TOGGLE),
           "After Power Loss": ("Power Off", "Power On", "Previous State"),
           "Wake On LAN": ("Disabled", "Boot to Network", "Boot to Hard Drive", "Boot to Normal Boot Order"),
           "Startup Delay (sec.)": tuple(str(seconds) for seconds in range(0, 61, 5))}


def change(body, read):
    node, setting, old = (body.get(k) for k in ("node", "setting", "old"))
    if (not isinstance(node, str) or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", node)
            or body.get("confirm") != node or body.get("acknowledge") is not True
            or not isinstance(setting, str) or setting in READ_ONLY or old not in OPTIONS.get(setting, ())):
        raise ValueError("Confirm the host and one supported BIOS change.")
    new = body.get("value")
    if new not in OPTIONS[setting] or new == old:
        raise ValueError("Review the new setting again.")
    host = read("/api/v1/nodes/" + node)
    meta, status = host["metadata"], host["status"]
    boot = status["nodeInfo"].get("bootID")
    if (not boot or boot != body.get("boot_id") or not meta.get("uid") or meta["uid"] != body.get("uid")
            or meta["name"] != node or meta.get("deletionTimestamp") or host["spec"].get("unschedulable")
            or not any(c["type"] == "Ready" and c["status"] == "True" for c in status["conditions"])):
        raise ValueError("The host changed or is unavailable. Reopen Hardware and check again.")
    options = OPTIONS[setting]
    allowed = [options, options[::-1]] if options == TOGGLE else [options]
    patterns = "|".join(shlex.quote(";".join(values)) for values in allowed)
    script = f"""set -eu
test "$(cat /proc/sys/kernel/random/boot_id)" = {shlex.quote(boot)}
cd /sys/class/firmware-attributes/hp-bioscfg
test "$(cat 'authentication/Setup Password/is_enabled')" = 0
test "$(cat authentication/SPM/is_enabled)" = 0
cd {shlex.quote("attributes/" + setting)}
test "$(cat type)" = enumeration
case "$(cat possible_values)" in {patterns}) ;; *) exit 1 ;; esac
test "$(cat current_value)" = {shlex.quote(old)}
printf '%s\\n' {shlex.quote(new)} > current_value
test "$(cat current_value)" = {shlex.quote(new)}
echo verified"""
    result = HOST.run(node, script, change="Change HP BIOS power setting", timeout=30)
    if result.exit_code or result.cut or result.stdout.strip() != "verified":
        raise ValueError("Could not confirm the saved BIOS setting. Check the host before trying again.")
    return {"saved": True, "node": node, "setting": setting, "value": new}
