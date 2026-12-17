"""A shared (ReadWriteMany) volume's trim, run by Homestead on its host.

Longhorn trims a shared volume through the volume's share-manager pod, and
that pod stops fstrim after one minute: longhorn-share-manager gives both
its gRPC call and the fstrim it runs a one-minute limit. A large shared
volume on hard disks needs longer, so Longhorn's trim of it timed out every
week ("context deadline exceeded") and the trim was reported as failed.

Homestead trims such a volume itself. On the host that runs the volume's
share-manager, the host runner (homestead_hostrun) finds a process of that
pod that has the volume mounted at /export/VOLUME, and runs the pod's own
fstrim in the pod's mount namespace (nsenter -m) over it in sections of
SECTION bytes, as many as fit in BUDGET seconds. fstrim must run there: given
the path through /proc/PID/root it looks the path up in the host's mounts,
takes the wrong disk's size, and trims nothing or miscounts. The
weekly trim's job saves where a step stopped, so its next step carries on
from there, and each step stays well inside the jobs loop's
OVERDUE_SECONDS. A section that runs past EACH seconds is tried again at
half the size, down to SMALLEST. A trim only gives back blocks no file
uses, so a section trimmed twice is harmless.
"""
import re

import homestead_hostrun as HOSTRUN
import homestead_pod_exec as POD_EXEC

SECTION = 4 << 30           # bytes of the filesystem one fstrim covers
SMALLEST = 256 << 20        # a section is not halved below this
BUDGET = 90                 # seconds of sections one step starts
EACH = 75                   # seconds one section may take
# The host run as a whole: BUDGET, plus the last section, plus finding the
# mount. With up to 60 s for the helper to start, a step ends within 260 s.
RUN_TIMEOUT = 200
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")

SCRIPT = r"""V=%(name)s; FROM=%(offset)d; STEP=%(section)d; BUDGET=%(budget)d; EACH=%(each)d
command -v nsenter >/dev/null 2>&1 && command -v timeout >/dev/null 2>&1 || { echo NOTOOLS; exit 0; }
P=""; DEV=""
for f in /proc/[0-9]*/mountinfo; do
  grep -q " /export/$V " "$f" 2>/dev/null || continue
  DEV=$(awk -v m="/export/$V" '$5 == m {print $3; exit}' "$f" 2>/dev/null)
  if [ -n "$DEV" ]; then p=${f#/proc/}; P=${p%%/mountinfo}; break; fi
done
[ -n "$P" ] || { echo NOMOUNT; exit 0; }
# The device's own size: statfs leaves out the filesystem's overhead, and an
# fstrim without a length counts wrongly and may cover the whole filesystem.
SIZE=$(( $(cat "/sys/dev/block/$DEV/size" 2>/dev/null || echo 0) * 512 ))
[ "$SIZE" -gt 0 ] || { echo NOSIZE; exit 0; }
START=$(date +%%s); OFF=$FROM; TOTAL=0
[ "$OFF" -lt "$SIZE" ] || { echo "DONE 0"; exit 0; }
while [ $(( $(date +%%s) - START )) -lt "$BUDGET" ]; do
  LEN=$STEP; LAST=0
  if [ $((OFF + STEP)) -ge "$SIZE" ]; then LEN=$((SIZE - OFF)); LAST=1; fi
  set -- -o "$OFF" -l "$LEN"
  OUT=$(timeout "$EACH" nsenter -t "$P" -m fstrim -v "$@" "/export/$V" 2>&1); RC=$?
  if [ "$RC" -ne 0 ]; then echo "FAIL $RC $(printf '%%s' "$OUT" | tr '\n' ' ' | cut -c1-300)"; exit 0; fi
  N=$(printf '%%s\n' "$OUT" | sed -n 's/.*(\([0-9][0-9]*\) bytes).*/\1/p' | head -n 1)
  TOTAL=$((TOTAL + ${N:-0}))
  [ "$LAST" = 1 ] && { echo "DONE $TOTAL"; exit 0; }
  OFF=$((OFF + STEP))
done
echo "AT $OFF $SIZE $TOTAL"
"""


def shared(volume):
    """Whether Longhorn trims this volume through a share-manager: a
    ReadWriteMany volume with a filesystem. A migratable volume (a VM's
    shared disk) is ReadWriteMany too, but has no share-manager."""
    spec = volume.get("spec") or {}
    return spec.get("accessMode") == "rwx" and not spec.get("migratable")


def script(name, offset=0, section=SECTION):
    if not NAME.fullmatch(str(name)):
        raise ValueError(f"unexpected volume name {name!r}")
    return SCRIPT % {"name": name, "offset": int(offset), "section": int(section), "budget": BUDGET, "each": EACH}


def size_words(n):
    for unit, size in (("GiB", 1 << 30), ("MiB", 1 << 20)):
        if n >= size:
            value = n / size
            return f"{value:.0f} {unit}" if value >= 10 or value == int(value) else f"{value:.1f} {unit}"
    return f"{n} bytes"


def step(volume, at=None, run=None):
    """One step of a shared volume's trim. volume is Longhorn's volume item;
    at is where the last step stopped ({"offset", "section", "trimmed"}), or
    empty to start. Returns (outcome, why, at): "running" with where to carry
    on, or the volume's outcome as the weekly trim counts them ("trimmed",
    "skipped", "unconfirmed" or "failed") with why."""
    run = run or HOSTRUN.run
    at = dict(at or {})
    name = volume["metadata"]["name"]
    node = (volume.get("status") or {}).get("currentNodeID") or ""
    if not node:
        return "skipped", "detached", at
    offset, section = int(at.get("offset") or 0), int(at.get("section") or SECTION)
    try:
        out, _ = run(node, script(name, offset, section), timeout=RUN_TIMEOUT)
    except POD_EXEC.ExecTimeout:
        return "unconfirmed", f"its trim on {node} did not finish within {RUN_TIMEOUT} s", at
    except Exception as error:
        return "failed", f"Homestead could not trim it on {node}: {str(error)[:240]}", at
    words = (out or "").strip().splitlines()[-1:] or [""]
    said = words[0].split()
    if said[:1] == ["DONE"]:
        return "trimmed", "", {}
    if said[:1] == ["AT"] and len(said) == 4 and all(s.isdigit() for s in said[1:]):
        trimmed = int(at.get("trimmed") or 0) + int(said[3])
        return "running", "", {"offset": int(said[1]), "size": int(said[2]), "section": section, "trimmed": trimmed}
    if said[:1] == ["NOTOOLS"]:
        return "failed", f"{node} has no nsenter or timeout command, which a shared volume's trim needs", at
    if said[:1] == ["NOSIZE"]:
        return "failed", f"the size of its device on {node} could not be read, so it could not be trimmed", at
    if said[:1] == ["NOMOUNT"]:
        return "failed", f"its share-manager on {node} has no mount of it, so it could not be trimmed", at
    if said[:2] == ["FAIL", "124"]:
        if section // 2 >= SMALLEST:
            return "running", "", {**at, "offset": offset, "section": section // 2}
        return "failed", f"a {size_words(section)} section did not finish within {EACH} s", at
    if said[:1] == ["FAIL"]:
        return "failed", f"fstrim on {node} said: {' '.join(said[2:]) or 'no reason given'}"[:300], at
    return "failed", f"the trim on {node} gave no result: {' '.join(said)[:200] or 'no output'}", at


def progress(at):
    """How far a shared volume's trim has got, in words: "40% done"."""
    size, offset = int(at.get("size") or 0), int(at.get("offset") or 0)
    return f"{min(99, round(100 * offset / size))}% done" if size else "starting"
