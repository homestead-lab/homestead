"""Commands for ordinary host updates. In validated mode the solver must exclude kernel packages."""
import fnmatch
import json
import re
import shlex

APT_REFRESH = "apt-get -o DPkg::Lock::Timeout=300 update"
APT_UPGRADE = ("DEBIAN_FRONTEND=noninteractive apt-get -y -o DPkg::Lock::Timeout=300 "
               "-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold upgrade --with-new-pkgs")
UPGRADE = {
    "apt": APT_REFRESH + " && " + APT_UPGRADE,
    "dnf": "dnf -y upgrade --refresh",
    "zypper": "zypper --non-interactive refresh && zypper --non-interactive update",
}

# Image and ABI-specific companion packages, including dependencies introduced by a newer meta package.
# linux-libc-dev and linux-firmware remain eligible for ordinary security updates.
APT_KERNEL = ("linux-image-*", "linux-signed-*", "linux-modules-*", "linux-headers-*", "linux-generic*",
              "linux-virtual*", "linux-aws*", "linux-azure*", "linux-gcp*", "linux-oracle*", "linux-oem*",
              "linux-kvm*", "linux-lowlatency*", "linux-raspi*", "linux-base-*", "rke2", "rke2-*", "k3s")
RPM_KERNEL = ("kernel", "kernel-*", "rke2", "rke2-*", "k3s")


def kernel_package(manager, name):
    """Recognize kernel-family updates in the manager's inventory, including multiarch names."""
    if manager == "apt":
        return any(fnmatch.fnmatchcase(name.split(":")[0], p) for p in APT_KERNEL)
    if manager in ("dnf", "zypper"):
        return any(fnmatch.fnmatchcase(name.split(".")[0], p) for p in RPM_KERNEL)
    return False


def kernel_observation(facts, offer):
    """A missing catalogue edge is a hold only when the host reports a newer kernel."""
    if not offer.get("reason"):
        return offer
    manager = facts.get("package_manager")
    abi = re.compile(r"(\d+)\.(\d+)\.(\d+)-(\d+)-([a-z0-9-]+)")
    current = abi.fullmatch(facts.get("kernel", ""))
    candidates = []
    for row in facts.get("updates") or []:
        name = row["name"]
        if manager == "apt" and current:
            match = re.fullmatch(r"linux-image-(?:unsigned-)?(.+)", name.split(":")[0])
            target = abi.fullmatch(match[1]) if match else None
            if target and target[5] == current[5]:
                version = tuple(map(int, target.groups()[:4]))
                if version > tuple(map(int, current.groups()[:4])):
                    candidates.append((version, name, target[0]))
        elif manager in ("dnf", "zypper") and name.split(".")[0] in ("kernel", "kernel-core", "kernel-default", "kernel-default-base"):
            return {**offer, "pending_package": name}
    if candidates:
        _, package, kernel = max(candidates)
        return {**offer, "pending_package": package, "pending_kernel": kernel, "from": current[0]}
    return offer


def inventory(facts, *, validated, offer=None):
    """Project observations into the packages this run can install, preserving the raw cache for custom mode."""
    if not facts or not validated:
        return facts
    manager = facts.get("package_manager")
    rows = facts.get("updates") or []
    ordinary = [row for row in rows if not kernel_package(manager, row["name"])]
    # Older zypper observations counted advisories without package identities. A
    # count spanning held and eligible packages cannot be ascribed to the latter.
    security = (sum(bool(row.get("security")) for row in ordinary)
                if len(rows) != len(ordinary) else facts.get("security", 0))
    if manager == "apt" and offer and offer.get("kernel"):
        ordinary.append({"name": "linux-image-" + offer["kernel"], "version": offer["version"], "security": False})
    return {**facts, "updates": ordinary, "security": security}


# Use the first specific pin in apt's *main* preferences file. Preserve every host
# preference after it, as well as the normal preferences.d fragments and dpkg holds.
_APT_POLICY = r'''(
set -eu
pref=$(mktemp)
trap 'rm -f -- "$pref"' EXIT
config=$(apt-config shell original Dir::Etc::preferences/f)
original=
eval "$config"
[ -n "$original" ] || { echo 'Cannot determine the host apt preferences' >&2; exit 1; }
printf '%s\n' 'Package: __KERNEL_NAMES__' 'Pin: version *' 'Pin-Priority: -1' '' > "$pref"
if [ -e "$original" ]; then cat "$original" >> "$pref"; fi
__UPGRADE__
)'''.replace("__KERNEL_NAMES__", " ".join(p + ":any" for p in APT_KERNEL)).replace(
    "__UPGRADE__", APT_UPGRADE.replace("apt-get -y", 'apt-get -o "Dir::Etc::Preferences=$pref" -y'))


# Zypper does not have a transaction-local --exclude option. Use libzypp's own
# lock format in a private copy, alongside a private config that retains host
# policy. Old libzypp reads one config; econf builds support same-name drop-ins.
_ZYPP_POLICY = r'''import configparser, os, subprocess, sys, tempfile
from pathlib import Path
explicit = os.environ.get("ZYPP_CONF")
files = {}
if explicit:
    files["zypp.conf"] = Path(explicit)
elif subprocess.run(["rpm", "-q", "--quiet", "--whatprovides", "libzypp(econf)"]).returncode == 0:
    vendor = subprocess.check_output(["rpm", "--eval", "%{_distconfdir}"], text=True).strip()
    if not os.path.isabs(vendor):
        raise SystemExit("Cannot identify the libzypp vendor configuration directory.")
    for root in (Path(vendor) / "zypp", Path("/run/zypp"), Path("/etc/zypp")):
        for file in [root / "zypp.conf", *root.glob("zypp.conf.d/*.conf")]:
            if file.exists():
                files[file.name if file.parent == root else "zypp.conf.d/" + file.name] = file
else:
    primary = Path("/etc/zypp/zypp.conf")
    if primary.exists():
        files["zypp.conf"] = primary
cfg = configparser.RawConfigParser(strict=False, delimiters=("=",), comment_prefixes=("#",))
cfg.optionxform = str
for _, file in sorted(files.items()):
    with file.open() as src:
        cfg.read_file(src)
if not cfg.has_section("main"):
    cfg.add_section("main")
main = cfg["main"]
original = Path(main.get("locksfile.path", str(Path(main.get("configdir", "/etc/zypp")) / "locks")))
if not original.is_absolute():
    raise SystemExit("Cannot identify the libzypp package locks.")
with tempfile.TemporaryDirectory() as folder:
    locks = Path(folder) / "locks"
    prior = original.read_bytes() if original.exists() and main.getboolean("locksfile.apply", True) else b""
    locks.write_bytes(prior + b"\n\n" + __LOCKS__)
    main["locksfile.apply"] = "true"
    main["locksfile.path"] = str(locks)
    config = Path(folder) / "zypp.conf"
    with config.open("w") as dest:
        cfg.write(dest)
    env = dict(os.environ, ZYPP_CONF=str(config))
    sys.exit(subprocess.call(["zypper", "--non-interactive", "--no-refresh", "update", "--no-force-resolution"], env=env))
'''.replace("__LOCKS__", repr("".join(
    f"type: package\nsolvable_name: {pattern}\nmatch_type: glob\n\n" for pattern in RPM_KERNEL).encode()))


# Use the distro's APT bindings for both selection and installation. Never fall
# back to "upgrade" when a host lacks bindings or the solver needs other changes.
_SECURITY = r'''import apt, apt_pkg, json, sys
apt_pkg.config.set("Dpkg::Options::", "--force-confold")
cache = apt.Cache()
names = set(json.loads(sys.argv[1]))
def allowed(package):
    return (package.is_installed and package.is_upgradable and
            package._pkg.selected_state != apt_pkg.SELSTATE_HOLD and
            any(origin.trusted and origin.origin in ("Ubuntu", "Debian") and
                origin.archive.endswith("-security") for origin in package.candidate.origins))
for name in sorted(names):
    package = cache[name]
    if not allowed(package):
        raise SystemExit("Security candidate changed for " + name)
    package.mark_install(auto_fix=False, auto_inst=False, from_user=False)
changes = cache.get_changes()
if (cache.broken_count or {p.fullname for p in changes} != {cache[n].fullname for n in names}
        or any(not p.marked_upgrade or not allowed(p) for p in changes)):
    raise SystemExit("Other package changes require manual review.")
if not cache.commit(allow_unauthenticated=False):
    raise SystemExit("Security installation failed.")
'''


def security_command(packages):
    if not packages or any(not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*(?::[a-z0-9-]+)?", name)
                           or kernel_package("apt", name) for name in packages):
        raise ValueError("Check the security package list before installing updates.")
    return ("DEBIAN_FRONTEND=noninteractive /usr/bin/python3 -c " + shlex.quote(_SECURITY)
            + " " + shlex.quote(json.dumps(sorted(set(packages)))))


def upgrade_command(manager, *, validated):
    if manager not in UPGRADE:
        raise ValueError(f"Unsupported host package manager {manager!r}")
    if not validated:
        return UPGRADE[manager]
    if manager == "apt":
        return APT_REFRESH + " && " + _APT_POLICY
    if manager == "dnf":
        return "dnf -y " + " ".join("--exclude=" + shlex.quote(p) for p in RPM_KERNEL) + " upgrade --refresh"
    return "zypper --non-interactive refresh && python3 -c " + shlex.quote(_ZYPP_POLICY)
