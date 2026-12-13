"""Run a host network change script (homestead_host_bonds, homestead_host_bridge)
with sh against a stand-in root, as the host would, with no host touched (#1703).

    out, root = run(script, {"50-cloud-init.yaml": text}, fail_unit="homestead-bond-apply")

The script's absolute paths (/etc, /var/lib/homestead, /run, /tmp, /sys) are
moved under a temporary root. netplan, systemd-run, systemctl and ip are stubs
that append their arguments to <root>/log (ip link delete also removes the
interface's folder): systemd-run fails ("Unit ... already
exists") for the unit named fail_unit, netplan generate fails when
fail_generate is set, and cp from the backup fails when fail_restore is set.
env: more environment for the script, as an inherited DONE. root.netplan() reads /etc/netplan back, root.log() the
stubs' calls. The edit the script runs is Python with PyYAML, as on the host.
"""
import os
import shutil
import stat
import subprocess
import sys
import tempfile

STUBS = {
    "netplan": 'echo "netplan $*" >> "$ROOT/log"\n'
               '[ "$1" = generate ] && [ -n "$FAIL_GENERATE" ] && { echo "bad YAML" >&2; exit 1; }\nexit 0\n',
    "systemd-run": 'echo "systemd-run $*" >> "$ROOT/log"\n'
                   'for a in "$@"; do [ -n "$FAIL_UNIT" ] && [ "$a" = "--unit=$FAIL_UNIT" ] && '
                   '{ echo "Failed to start transient timer unit: Unit $FAIL_UNIT.timer already exists." >&2; exit 1; }; done\n'
                   'exit 0\n',
    "systemctl": 'echo "systemctl $*" >> "$ROOT/log"\nexit 0\n',
    "ip": 'echo "ip $*" >> "$ROOT/log"\n'
          '[ "$1" = link ] && [ "$2" = delete ] && rm -rf "$ROOT/sys/class/net/$3"\nexit 0\n',
    "cp": '[ -n "$FAIL_RESTORE" ] && case "$2" in *var/lib/homestead*) echo "cp: cannot read $2" >&2; exit 1;; esac\n'
          'exec "$REAL_CP" "$@"\n',
}
MOVED = ("/etc/", "/var/lib/homestead", "/run/", "/tmp/", "/sys/")


def _text(path):
    with open(path) as handle:
        return handle.read()


class Root:
    def __init__(self, path):
        self.path = path

    def netplan(self):
        folder = os.path.join(self.path, "etc", "netplan")
        return {name: _text(os.path.join(folder, name)) for name in sorted(os.listdir(folder))}

    def log(self):
        try:
            return _text(os.path.join(self.path, "log"))
        except FileNotFoundError:
            return ""

    def exists(self, path):
        return os.path.exists(self.path + path)


def run(script, files, fail_unit="", fail_generate=False, sys_net=(), fail_restore=False, env=None):
    """Run script; returns (stdout + stderr, Root). sys_net: interface folders
    to make under /sys/class/net (each a path below it, such as "br0/brif")."""
    root = tempfile.mkdtemp(prefix="netplan-stand-in-")
    for folder in ("etc/netplan", "etc/cloud/cloud.cfg.d", "var/lib/homestead", "run", "tmp", "bin", "sys/class/net"):
        os.makedirs(os.path.join(root, folder), exist_ok=True)
    for folder in sys_net:
        os.makedirs(os.path.join(root, "sys/class/net", folder), exist_ok=True)
    for name, text in files.items():
        with open(os.path.join(root, "etc", "netplan", name), "w") as handle:
            handle.write(text)
    for name, body in STUBS.items():
        path = os.path.join(root, "bin", name)
        with open(path, "w") as handle:
            handle.write("#!/bin/sh\n" + body)
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
    # python3 is the one running the tests, with its PyYAML.
    os.symlink(sys.executable, os.path.join(root, "bin", "python3"))
    for prefix in MOVED:   # marked first: the root may itself be under /tmp
        script = script.replace(prefix, "\0" + prefix)
    script = script.replace("\0", root)
    env = dict(os.environ, PATH=os.path.join(root, "bin") + os.pathsep + os.environ.get("PATH", ""), ROOT=root,
               FAIL_UNIT=fail_unit, FAIL_GENERATE="1" if fail_generate else "", FAIL_RESTORE="1" if fail_restore else "",
               REAL_CP=shutil.which("cp"), **(env or {}))
    done = subprocess.run(["sh", "-c", script], capture_output=True, text=True, env=env, timeout=60)
    return done.stdout + done.stderr, Root(root)


def clean(root):
    shutil.rmtree(root.path, ignore_errors=True)
