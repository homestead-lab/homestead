"""The names Homestead gives the objects it owns, and the keys it writes on them.

Every object Homestead creates is called homestead-something, and every label
or annotation it writes is homestead.io/something. The helpers here keep that
in one place, so no module spells a name or key its own way.
"""

import hashlib
import urllib.parse

import homestead_version

BRAND = "homestead"
DOMAIN = "homestead.io"
NODEPROBE = f"{BRAND}-nodeprobe"

# Where Homestead's own image is published.
IMAGE = "ghcr.io/homestead-lab/homestead"
# What Homestead's helper pods and init containers run: its own image, of this
# release. It is one image Homestead builds, upgrades (apk upgrade) and scans,
# and the node probe has already put it on every node. The stock alpine:3.24
# they ran before 2.9.1-dev.10 can lag Alpine's fixes (December 2026: OpenSSL
# and busybox). The image defaults to Homestead's own user, so a helper that
# needs root asks for runAsUser 0.
HELPER_IMAGE = IMAGE + ":" + homestead_version.VERSION

kget = None


def bind(_kget):
    global kget
    kget = _kget


def key(suffix):
    """The annotation or label key to write."""
    return f"{DOMAIN}/{suffix}"


def read(meta, suffix, default=""):
    """An annotation or label value from a dict of them."""
    return (meta or {}).get(key(suffix), default)


def written_helper_image(image):
    """Whether image is one a helper container was written with: Homestead's
    own image of any release, or the stock alpine:3.24 of earlier releases."""
    image = str(image or "")
    return (image.startswith(IMAGE + ":") or image == "alpine:3.24"
            or image.startswith(("alpine:3.24@", "docker.io/library/alpine:3.24")))


def object_name(suffix, namespace=None, kind="configmaps"):
    """What Homestead calls its own object of this kind."""
    return f"{BRAND}-{suffix}"


def fitted(name, limit=63):
    """A Kubernetes name built from a volume, node or path, kept as it is when
    it fits; else cut and ended in a hash of the whole name, so two that start
    the same never share one object (#596)."""
    if len(name) <= limit:
        return name
    digest = hashlib.sha256(name.encode()).hexdigest()[:8]
    return f"{name[:limit - 9].rstrip('-.')}-{digest}"


def labels(task, app=None, **extra):
    """The labels to put on something Homestead creates."""
    made = {key("task"): task}
    if app:
        made[key("app")] = app
    made.update({key(name.replace("_", "-")): value for name, value in extra.items()})
    return made


def _items(path):
    """Every row of a list, or an error: a list that failed, came back
    without items or was cut short is never read as nothing there (#1734).
    A caller that wants "none" on failure catches it."""
    listing = kget(path)
    if (not isinstance(listing, dict) or not isinstance(listing.get("items"), list)
            or (listing.get("metadata") or {}).get("continue")):
        raise ValueError(f"Kubernetes returned an incomplete list for {path.split('?')[0]}. Refresh and try again.")
    return listing["items"]


def find(path, suffix, value=None):
    """Items carrying this label (with this value, when one is given)."""
    query = key(suffix) if value is None else f"{key(suffix)}={value}"
    return _items(f"{path}?labelSelector={urllib.parse.quote(query)}")


def label_of(meta, suffix, default=""):
    """A label on a fetched object."""
    return read((meta or {}).get("labels", {}) or {}, suffix, default)


def annotation_of(meta, suffix, default=""):
    return read((meta or {}).get("annotations", {}) or {}, suffix, default)


def nodeprobe_pods(namespace):
    """The probe DaemonSet's pods."""
    return _items(f"/api/v1/namespaces/{namespace}/pods?labelSelector=app%3D{NODEPROBE}")
