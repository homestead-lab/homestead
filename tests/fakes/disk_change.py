"""A disk change running on a host for the length of a block, as another request
makes it: the real per-host lock (homestead_disk_host_lock), held by a thread of
its own in homestead_operations.DATA_DIR, which the test points at a folder."""
import contextlib
import threading

import homestead_disk_host_lock as HOST_LOCK

SETTING_UP = "Setting up /dev/sdb"


@contextlib.contextmanager
def running(node="node-1", what=SETTING_UP, disk=True):
    """disk=False: another holder of the host's lock, such as an OS update's launch."""
    started, done = threading.Event(), threading.Event()

    def change():
        with HOST_LOCK.held(node, what, disk=disk):
            started.set()
            done.wait(60)

    worker = threading.Thread(target=change, daemon=True)
    worker.start()
    if not started.wait(10):
        raise AssertionError("the disk change did not start")
    try:
        yield
    finally:
        done.set()
        worker.join(10)
