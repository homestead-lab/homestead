"""The job store's lock is never held across a host script, and nobody waits
for it without limit (#1734).

Four kinds of job (a V2 disk conversion, Longhorn runtime maintenance, a disk
allocation, a V2 clean-up) ran their host scripts - up to two minutes - while
the jobs loop held the store's lock, so every start, cancel and save waited:
without limit on the leader's copy, and only 10 s on any other copy before
"The shared job store is busy". They now step outside it, as the host jobs
do, and their requests that change a running job hold the job's own lock."""
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

import homestead_job_steps as STEPS
import homestead_operations as OPS
import homestead_shared as SHARED

KINDS = ("disk-v2-convert", "longhorn-runtime", "disk-allocation", "longhorn-v2-cleanup")


class StoreLockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(OPS, "DATA_DIR", self.tmp))
        self.enterContext(mock.patch.dict(OPS.RESOLVERS))
        self.enterContext(mock.patch.dict(OPS._tidied, {"at": time.time()}))
        self.addCleanup(OPS._wake.clear)
        self.addCleanup(lambda: (STEPS._errors.clear(), STEPS._last.clear()))
        self.addCleanup(lambda: self.assertTrue(STEPS.wait(10), "a step of this test never ended"))

    def test_a_host_look_of_each_kind_runs_without_the_store_lock(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                looking, done = threading.Event(), threading.Event()

                def host_look(item):
                    looking.set()
                    done.wait(10)       # the host script, minutes on a slow host
                    return "running", 50, "Looked at the host"

                OPS.RESOLVERS[kind] = host_look
                node = f"node-{KINDS.index(kind) + 1}"   # one job per host: they refuse to share one
                OPS.start(kind, "A storage job", {"kind": "Node", "name": node}, "/", {"node": node})
                loop = threading.Thread(target=OPS.list_operations, kwargs={"wait": False})
                loop.start()
                self.assertTrue(looking.wait(5))
                started = []
                # A request on the same copy, while the look runs: it does not wait for it.
                other = threading.Thread(target=lambda: started.append(
                    OPS.start("loop-test", "Another", {"kind": "Thing", "name": kind, "namespace": "lab"}, "/", {})))
                other.start()
                other.join(3)
                done.set()
                loop.join(5)
                self.assertTrue(started, f"a start waited for a {kind} host look")
                self.assertTrue(STEPS.wait(10))

    def test_a_request_changing_a_job_waits_for_its_step_and_then_says_so(self):
        job = OPS.start("disk-allocation", "Grow", {"kind": "Node", "name": "node-1"}, "/", {"node": "node-1"})
        stepping, end = threading.Event(), threading.Event()

        def step():
            with OPS._job_lock(job["id"]):
                stepping.set()
                end.wait(10)

        thread = threading.Thread(target=step)
        thread.start()
        self.addCleanup(lambda: (end.set(), thread.join(5)))
        self.assertTrue(stepping.wait(5))
        with mock.patch.object(OPS, "REQUEST_WAIT", 0.2):
            with self.assertRaises(ValueError) as caught:
                with OPS.job_transaction(job["id"]):
                    pass
        self.assertIn("taking a step", str(caught.exception))
        end.set()
        thread.join(5)
        with OPS.job_transaction(job["id"]) as tx:
            self.assertEqual([job["id"]], [item["id"] for item in tx.items])


    def test_a_request_running_a_host_script_holds_the_job_not_the_store(self):
        """Longhorn runtime's "Check again" reads the host's saved state, up to two
        minutes: starts and cancels of other jobs go on meanwhile, and the job's
        own step does not run beside it."""
        import homestead_longhorn_runtime as RUNTIME
        self.enterContext(mock.patch.object(RUNTIME, "ops", OPS))
        ref = {"node": "node-1", "disk": "disk-1", "request_id": "a" * 24, "phase": "staged",
               "runtime_bytes": 1, "available_bytes": 2, "retained": [],
               "hardware": {"device": "/dev/sdx", "by_id": "/dev/disk/by-id/example", "size_bytes": 10}}
        job = OPS.start(RUNTIME.KIND, "Runtime maintenance", {"kind": "Node", "name": "node-1"}, "/", ref)
        reading, done, outcome = threading.Event(), threading.Event(), []

        def host_read(node, code, **kwargs):
            reading.set()
            done.wait(10)       # the host script
            return {"phase": "staged"}

        self.enterContext(mock.patch.object(RUNTIME, "_recheck", lambda ref: None))
        self.enterContext(mock.patch.object(RUNTIME, "_call", host_read))
        def ask():
            try:
                outcome.append(RUNTIME.recheck(job["id"]))
            except Exception as error:
                outcome.append(error)
        request = threading.Thread(target=ask)
        request.start()
        self.addCleanup(lambda: (done.set(), request.join(5)))
        self.assertTrue(reading.wait(5))
        started = []
        other = threading.Thread(target=lambda: started.append(
            OPS.start("loop-test", "Another", {"kind": "Thing", "name": "x", "namespace": "lab"}, "/", {})))
        other.start()
        other.join(3)
        self.assertTrue(started, "a start waited for the request's host script")
        with self.assertRaises(TimeoutError):      # the job's own step: not beside it
            with OPS._job_lock(job["id"]):
                pass
        done.set()
        request.join(5)
        self.assertEqual(1, len(outcome))
        self.assertNotIsInstance(outcome[0], Exception, outcome[0])
        self.assertEqual("staged", outcome[0]["phase"])


class ThreadWaitTests(unittest.TestCase):
    def test_a_strict_lock_held_by_another_thread_gives_up_after_its_time(self):
        """On the leader's own copy the wait had no limit; another copy gave up after 10 s."""
        directory = self.enterContext(tempfile.TemporaryDirectory())
        lock = OPS._lock
        self.enterContext(mock.patch.object(lock, "directory", lambda: directory))
        self.enterContext(mock.patch.object(lock, "timeout", 0.2))
        held, end = threading.Event(), threading.Event()

        def hold():
            with lock:
                held.set()
                end.wait(10)

        thread = threading.Thread(target=hold)
        thread.start()
        self.addCleanup(lambda: (end.set(), thread.join(5)))
        self.assertTrue(held.wait(5))
        began = time.monotonic()
        with self.assertRaises(TimeoutError) as caught:
            with lock:
                pass
        self.assertLess(time.monotonic() - began, 3)
        self.assertIn("busy", str(caught.exception))

    def test_any_other_strict_lock_held_by_another_thread_is_still_waited_for(self):
        """Only a lock made bounded (the job store; the platform policy since #1743,
        tests/test_policy_lock_busy.py) has its wait bounded: any other strict lock
        held by another thread is still waited for, as before."""
        import homestead_imports as IMPORTS
        directory = self.enterContext(tempfile.TemporaryDirectory())
        lock = IMPORTS.SOURCE_LOCK
        self.enterContext(mock.patch.object(lock, "directory", lambda: directory))
        self.enterContext(mock.patch.object(lock, "timeout", 0.2))
        held, end, waited = threading.Event(), threading.Event(), []

        def hold():
            with lock:
                held.set()
                end.wait(10)

        def wait():
            with lock:
                waited.append(1)

        holder = threading.Thread(target=hold)
        holder.start()
        self.assertTrue(held.wait(5))
        waiter = threading.Thread(target=wait)
        waiter.start()
        waiter.join(0.6)                 # three times its timeout
        self.assertTrue(waiter.is_alive(), "it is still waiting, not failed")
        end.set()
        holder.join(5)
        waiter.join(5)
        self.assertEqual([1], waited)

    def test_the_same_thread_still_takes_it_again(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        lock = SHARED.SharedLock("operations", strict=True, directory=lambda: directory, timeout=0)
        with lock:
            with lock:
                pass


if __name__ == "__main__":
    unittest.main()
