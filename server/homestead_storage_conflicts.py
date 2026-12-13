"""Shared-history storage exclusions; no cluster writes or name-based adoption.

Claim identities include the namespace. Longhorn handles are a different key
from PV names: they are not interchangeable, even when provisioners make them
look alike. The creating workflow must capture both from its reviewed binding.
"""

KINDS = {"volume-rename", "reclass", "snapshot-delete", "snapshot-revert", "restart-prep", "volume-delete", "volume-restore", "disk-v2-convert", "disk-allocation", "longhorn-runtime", "longhorn-v2-cleanup", "vm-disk-remove"}
TERMINAL = {"succeeded", "failed", "cancelled"}
# A disk job whose host was removed, ended by a person after a review
# (homestead_host_gone): settled, like a finished one. The kinds it applies to,
# and the phases at which each phase-decided kind is settled.
HOST_GONE = "host-gone"
HOST_GONE_KINDS = ("disk-v2-convert", "disk-allocation", "longhorn-runtime")
_SETTLED = {"disk-v2-convert": ("complete", "cancelled", HOST_GONE), "disk-allocation": ("complete", "cancelled", HOST_GONE),
            "longhorn-runtime": ("retired", HOST_GONE), "longhorn-v2-cleanup": ("complete",),
            "vm-disk-remove": ("done", "failed")}
ENDED = "This job was ended because its host was removed; review a new one for the host that is there now."


def targets(kind, ref, resource=None):
    resource = resource or {}
    ns = ref.get("namespace") or resource.get("namespace")
    result = set()
    def claim(name):
        if ns and name:
            result.add(("claim", ns, name))
    def pv(name):
        if name:
            result.add(("pv", name))
    def handle(name):
        if name:
            result.add(("longhorn", name))
    if kind == "disk-v2-convert":
        for row in ref.get("volumes", []):
            handle(row.get("volume"))
    elif kind == "volume-rename":
        claim(ref.get("claim")); claim(ref.get("temp")); pv(ref.get("old_pv")); handle(ref.get("volume"))
        result.update(("deployment",ns,n) for n in ref.get("apps", {}))
    elif kind == "reclass":
        result.update(("deployment",ns,c["name"]) for c in ref.get("consumers", []) if c.get("kind") == "Deployment")
        claim(ref.get("claim") or resource.get("name")); claim(ref.get("temp"))
        for name in (ref.get("old_pv"), ref.get("new_pv")):
            pv(name)
        for row in ref.get("copy_claims", {}).values():
            pv(row.get("pv"))
            if row.get("csi_driver") == "driver.longhorn.io":
                handle(row.get("csi_handle"))
    elif kind in ("snapshot-delete", "snapshot-revert", "restart-prep"):
        claim(ref.get("claim")); handle(ref.get("volume"))
        if kind == "restart-prep":
            for row in ref.get("pending", []):
                handle(row["volume"])
                if row.get("claim") and row.get("namespace"):
                    result.add(("claim", row["namespace"], row["claim"]))
    elif kind == "restore-swap":
        # Restore into an app (#743): both claims and the app's volume, while it runs.
        claim(ref.get("old_claim")); claim(ref.get("new_claim")); handle(ref.get("old_volume"))
    elif kind == "vm-disk-remove":
        claim(ref.get("name"))
    elif kind in ("volume-delete", "volume-restore"):
        if not ref.get("released"):   # a Released volume's claim name is another volume's now (#932)
            claim(ref.get("name") or resource.get("name"))
        pv(ref.get("pv")); handle(ref.get("volume"))
    return result


def settled(item):
    """A phase-decided disk job that has nothing left to finish: the one rule
    unresolved() and the disk modules' own no-forget checks read."""
    return (item.get("ref") or {}).get("phase") in _SETTLED.get(item.get("kind"), ())


def cancelled_and_put_back(item):
    """A legacy move someone cancelled, finished putting back. An older Cancel left
    its retained flag set, which locked its volume for good; there is nothing to retain."""
    ref = item.get("ref") or {}
    return (item.get("kind") == "reclass" and item.get("status") == "cancelled"
            and ref.get("phase") == "rolled-back" and "storage_protocol" not in ref)


def unresolved(item):
    """A timeout or stopped tracking is not proof that a storage write ended."""
    if item.get("kind") in ("restore-swap", "restart-prep"):
        return item.get("status") not in TERMINAL
    if item.get("kind") not in KINDS:
        return False
    if cancelled_and_put_back(item):
        return False
    ref = item.get("ref", {})
    if item.get("kind") in _SETTLED:
        return not settled(item)
    if ref.get("retain_resources") or item.get("status") not in TERMINAL:
        return True
    if item.get("status") == "succeeded":
        return False
    if item.get("kind") == "reclass" and ref.get("phase") in ("done", "rolled-back"):
        return False
    # Older cleanup records explicitly acknowledge completed cleanup. Merely
    # hiding a failed operation has never supplied that evidence.
    return not item.get("cleaned") and bool(targets(item.get("kind"), ref, item.get("resource")))


def conflicts(items, kind, ref, resource=None):
    wanted = targets(kind, ref, resource)
    gated = ("volume-rename", "reclass", "disk-v2-convert", "restore-swap")
    return [item for item in items if (kind in gated or item.get("kind") in gated)
            and unresolved(item) and wanted & targets(item.get("kind"), item.get("ref", {}), item.get("resource"))]


def _holds_v2(kind, ref):
    """Jobs a V2 disk conversion must not overlap: a Longhorn upgrade (a
    platform-upgrade of the longhorn component) restarts the instance
    managers it depends on; a shut-down or OS rollout stops its host."""
    return kind in ("cluster-shutdown", "os-rollout") or kind == "platform-upgrade" and (ref or {}).get("component") == "longhorn"


def require_clear(items, kind, ref, resource=None):
    if kind in ("node-power", "cluster-shutdown", "os-rollout") and any(
            i.get("kind") == "restart-prep" and unresolved(i) for i in items):
        raise ValueError("Storage preparation is running. Check its progress in Jobs before restarting hosts.")
    for item in items:
        if item.get('kind') != 'longhorn-v2-cleanup' or not unresolved(item): continue
        row = next((r for r in item['ref'].get('nodes', []) if r['node'] == ref.get('node')), None)
        restart = kind == 'node-power' and ref.get('action') == 'reboot' and row and row.get('phase') in ('restart-required', 'staging')
        if kind == 'longhorn-v2-prepare' or _holds_v2(kind, ref) or row and kind in ('node-power', 'host-os', 'disk-v2-convert', 'disk-allocation', 'longhorn-runtime') and not restart:
            raise ValueError('Finish V2 resource cleanup before changing this host or upgrading Longhorn')
    runtime = [i for i in items if i.get('kind') == 'longhorn-runtime' and unresolved(i)]
    for item in runtime:
        saved = item.get('ref') or {}
        same_host = saved.get('node') == ref.get('node')
        # A reboot is part of the approved workflow, but still goes through
        # the ordinary workload/quorum/storage maintenance review.
        reboot = (kind == 'node-power' and ref.get('action') == 'reboot'
                  and saved.get('phase') in ('staged', 'retire-staged'))
        if _holds_v2(kind, ref) or (same_host and kind in ('disk-v2-convert', 'disk-allocation', 'node-power', 'host-os',
                'host-promote', 'longhorn-v2-prepare', 'disk-retire', 'longhorn-runtime') and not reboot):
            raise ValueError('Finish the saved Longhorn runtime maintenance first. This host and Longhorn wait for it.')
    if (_holds_v2(kind, ref) and any(i.get("kind") in ("disk-v2-convert", "disk-allocation") and unresolved(i) for i in items)
            or kind in ("disk-v2-convert", "disk-allocation") and any(_holds_v2(i.get("kind"), i.get("ref")) and i.get("status") not in TERMINAL for i in items)):
        raise ValueError("Finish disk preparation before upgrading V2 instance managers or shutting down hosts.")
    host_kinds = {"disk-v2-convert", "disk-allocation", "node-power", "host-os", "host-promote", "longhorn-v2-prepare", "disk-retire"}
    if kind in host_kinds and any(i.get("ref", {}).get("node") == ref.get("node")
            and i.get("kind") in host_kinds and (kind in ("disk-v2-convert", "disk-allocation") or i.get("kind") in ("disk-v2-convert", "disk-allocation"))
            and (unresolved(i) if i.get("kind") in ("disk-v2-convert", "disk-allocation") else i.get("status") not in TERMINAL) for i in items):
        raise ValueError("This host has a disk preparation or maintenance job. Finish or review it before changing the host.")
    if conflicts(items, kind, ref, resource):
        raise ValueError("This volume has another storage job or an unresolved outcome. Finish or review that job before starting a new operation.")
