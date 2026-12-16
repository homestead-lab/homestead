"""Stopping a copy of Homestead (#1733): an update, a drain or a restart.

The kubelet sends SIGTERM, waits terminationGracePeriodSeconds (30, in
deploy/deploy.yaml and the chart), then kills. Homestead used to exit at once,
so with two or more copies a rolling update refused connections and reset
requests in flight, and a request half way through several writes stopped
there. Now, on SIGTERM, on a thread of its own (a signal handler must return
quickly):

1. /readyz answers not ready, and the leader lease is handed over (waiting
   RELEASE_WAIT at most for the API; the lease is not taken again);
2. when the Deployment rolls (its strategy is RollingUpdate, or it asks for
   two or more copies), Homestead keeps answering for LINGER seconds, so the
   Service stops sending it new requests before it stops taking them: in a
   rolling update the new pod is already serving. With Recreate and one copy
   there is nowhere else to send them, so it does not wait;
3. it stops taking requests (a new one gets 503 with Retry-After), and waits
   up to DRAIN seconds for the requests in flight and the job steps in flight
   (homestead_job_steps) to finish;
4. it exits.

One deadline is taken at SIGTERM, GRACE - MARGIN seconds away: every step,
the Deployment read included, gets at most what is left of it, so the stop
ends before the kubelet kills the pod.
"""
import os
import signal
import threading
import time
import urllib.parse

import homestead_job_steps as STEPS
import homestead_kube as KUBE
import homestead_leader as LEADER
import homestead_names as NAMES
import homestead_self as SELF

LINGER = 5
DRAIN = 20
RELEASE_WAIT = 2
GRACE = 30          # terminationGracePeriodSeconds in deploy/deploy.yaml
MARGIN = 1          # left before the kill, for the exit itself

_stopping = threading.Event()


def stopping():
    """Whether this copy has been told to stop."""
    return _stopping.is_set()


def _leaving():
    return "this copy is stopping" if stopping() else ""


LEADER.decline_when(_leaving)


def rolling():
    """Whether another pod serves while this one stops: the Deployment rolls
    (RollingUpdate) or asks for two or more copies. True when it could not be
    read, so a copy that cannot tell waits for the Service rather than risk it."""
    try:
        path = (f"/apis/apps/v1/namespaces/{urllib.parse.quote(SELF.NS, safe='')}"
                f"/deployments/{urllib.parse.quote(NAMES.BRAND, safe='')}")
        spec = KUBE.kget(path, timeout=RELEASE_WAIT).get("spec") or {}
        return ((spec.get("strategy") or {}).get("type") or "RollingUpdate") == "RollingUpdate" or (
            int(spec.get("replicas") or 1) > 1)
    except Exception:
        return True


def _within(fn, seconds, default=None):
    """fn() on a thread of its own, waited for at most seconds; default when it
    has not answered by then (or raised)."""
    answer = [default]

    def call():
        try:
            answer[0] = fn()
        except Exception:
            pass
    worker = threading.Thread(target=call, name="shutdown-step", daemon=True)
    worker.start()
    worker.join(max(0.0, seconds))
    return answer[0] if not worker.is_alive() else default


def stop(server, *, rolls=rolling, release=LEADER.release, steps_wait=STEPS.wait,
         sleep=time.sleep, clock=time.monotonic, exit=os._exit):
    """Stop this copy as the module docstring says, then exit."""
    deadline = clock() + GRACE - MARGIN
    _stopping.set()
    print("Homestead is stopping: finishing the requests in flight", flush=True)
    _within(release, min(RELEASE_WAIT, deadline - clock()))
    if _within(rolls, min(RELEASE_WAIT, deadline - clock()), default=True):
        sleep(max(0.0, min(LINGER, deadline - clock())))
    server.closing = True
    end = min(clock() + DRAIN, deadline)
    while server.active > 0 and clock() < end:
        sleep(0.1)
    if not steps_wait(max(0.0, end - clock())):
        print("Homestead stopped with job steps still running; the jobs carry on from their last step", flush=True)
    exit(0)


def install(server):
    """Stop gracefully on SIGTERM (called once, from server.py's main)."""
    def on_term(*_):
        if stopping():
            return
        _stopping.set()
        threading.Thread(target=stop, args=(server,), name="shutdown", daemon=True).start()
    signal.signal(signal.SIGTERM, on_term)
