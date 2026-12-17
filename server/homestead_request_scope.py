"""What a request binds on its handler's thread ends with the request.

The request role (homestead_host_access) and the person a change is signed as
(homestead_changes.REQUEST.user) are thread locals the handler binds for each
request. They were cleared only when the next request began, so between
requests they still named the last caller: work later on that thread, or a
test that drives the handler in its own thread, read them."""
import functools

import homestead_changes as CHANGES
import homestead_host_access as HOSTACCESS
import homestead_read_deadline as DEADLINE

# GET connections that stay open as long as someone uses them: no deadline.
LONG_CONNECTIONS = ("/api/console", "/api/node/shell", "/api/vm/console")

# POST routes that only read: what a person reviews before acting (a preview,
# a plan), sent as POST for its body. Each has a page read's deadline (#1780),
# so a slow cluster answers "try again" here too instead of holding the dialog
# for every read's own timeout. Listed only when the route changes nothing a
# person would see: no cluster object or job is made or changed (IPAM's
# automatic record of a node's subnet and KubeVirt's expand-vm-spec, which
# stores nothing, are allowed). A change keeps its own timeouts. Left out:
# /api/image-updates/preview, whose registry reads (not the cluster's) come
# first and would spend the deadline.
READ_ONLY_POSTS = (
    "/api/changes/undo/preview",
    "/api/compose/preview",
    "/api/container/command/preview",
    "/api/disks/retire/plan",
    "/api/edit/preview",
    "/api/firewall/preview",
    "/api/import/preview",
    "/api/move/preview",
    "/api/network/plan",
    "/api/operations/cancel-plan",
    "/api/preview",
    "/api/vm-disks/remove-plan",
    "/api/vm/create/preview",
    "/api/vm/edit/preview",
    "/api/volumes/reclass/plan",
    "/api/workloads/rebalance/review",
)


def unbind():
    """Back to Homestead's own scope on this thread: no caller's role (None,
    which host access and the Kubernetes guard read as Homestead itself,
    unchecked, as _begin() always set it) and no one to sign changes as.
    This ends a request's binding; it does not tighten anything."""
    CHANGES.REQUEST.user = None
    HOSTACCESS.set_role(None)
    DEADLINE.end()


def begin(handler):
    """A request starts: nothing of the last one bound, and the Kubernetes
    reads of a GET or a READ_ONLY_POSTS preview given one deadline together
    (homestead_read_deadline)."""
    unbind()
    path = (getattr(handler, "path", "") or "").split("?", 1)[0]
    method = getattr(handler, "command", None)
    if (method == "GET" and path not in LONG_CONNECTIONS) or (method == "POST" and path in READ_ONLY_POSTS):
        DEADLINE.begin()


def unbinds_after(decorator):
    """decorator(method), unbinding when the request ends, also when it raises."""
    def wrap(method):
        inner = decorator(method)

        @functools.wraps(method)
        def handled(handler):
            try:
                return inner(handler)
            finally:
                unbind()
        return handled
    return wrap
