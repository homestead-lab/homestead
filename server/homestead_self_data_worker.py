"""Independent self-data worker loop and read-only progress HTTP surface.

No application imports (homestead_http and homestead_response_headers
stand on their own), data-directory access, account secrets or file journal.
The deployment wrapper must supply the pinned API handle, narrow Kubernetes
client and current admission adapter. Source setup hands control over only after
the final review, writer drain and durable local publication.
"""
import datetime
import hashlib
import hmac
import http.client
import json
import re
import threading
import time
import urllib.error
from http.cookies import SimpleCookie

import homestead_http as HTTP
import homestead_response_headers as RESPONSE_HEADERS
import homestead_self_data_anchor as A
import homestead_self_data_coordinator as C
import homestead_self_data_cookie as COOKIE
import homestead_log_view as LOG_VIEW
from homestead_storage_journal import Held


STAGES = (
    ("prepare", "Prepare"), ("quiesce", "Stop Homestead"), ("copy", "Copy and check data"),
    ("verify", "Release copy mounts"), ("switch", "Select new volume"),
    ("start", "Start and check Homestead"), ("done", "Complete"),
)
DESCRIPTIONS = {
    "prepare": "Preparing the move. Homestead has not been stopped yet.",
    "quiesce": "Waiting for Homestead's pods and volume mounts to stop.",
    "copy": "Copying and checking the data. A byte percentage is not available.",
    "verify": "Data verified. Waiting for the copy pod to release both volumes.",
    "switch": "Selecting the new volume while Homestead remains stopped.",
    "start": "Waiting for every Homestead replica to start on the new volume.",
    "done": "Homestead is ready on the new volume. The original volume is retained.",
}

# How long the Kubernetes API may stay unreachable before the move holds. An
# API restart or a timeout is retried on the next tick from the durable record;
# a write whose outcome is unknown still holds at once (its journal says so).
OUTAGE_LIMIT = 300
TRANSIENT_CODES = (429, 500, 502, 503, 504)
# After this long on the new volume without every replica ready, the status
# says so. It is not a hold: a hold would keep the new pods unready (the
# fence answers 503 while held), and returning to the original volume is
# not allowed after cutover anyway.
READY_WARN = 900
# How long the move waits for a host that is down before it holds, while it could still
# go back to the original volume: recovery works only on a held move. After a start request
# a hold would keep the new pods unready, and nothing else can be done, so that wait has no limit.
HOST_LIMIT = 1800
# How long it waits for the memory figure of a host just back before it holds.
FIGURE_LIMIT = 300
# What the progress page answers at once. Each open page has one request going, every
# 3 seconds, and it can take as long as the Kubernetes API does; one told to come back
# (503) asks again. The health checks have places of their own (homestead_http).
PAGE_REQUESTS = 32
PAGE_CONNECTIONS = 128      # with the spare ones browsers keep, up to six for each
PAGE_SECONDS = 10           # how long one may stay silent; a request arrives whole within HTTP.HEADER_SECONDS


def _names(hosts, room=120):
    """Host names for a message that has a size limit: a hold that can't be written is
    a hold no one can act on."""
    shown, left = [], room
    for host in hosts:
        if len(host) > left:
            break
        shown.append(host)
        left -= len(host) + 2
    if not shown:
        shown = [hosts[0][:room - 3] + "..."]
    rest = len(hosts) - len(shown)
    return ", ".join(shown) + (f" and {rest} more" if rest else "")


def transient(error):
    """Whether error, or what it was raised from, is the API not answering:
    a timeout, a refused or reset connection, or a 429/5xx reply. A refusal
    (403, 404, 409, 422) and every safety check's own Held are not."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, urllib.error.HTTPError):
            return error.code in TRANSIENT_CODES
        if getattr(error, "transient", False) is True or isinstance(error, (OSError, http.client.HTTPException)):
            return True
        # __context__ too: the move's wrappers raise Held(...) from None, which
        # keeps only that link. Following it is safe: a hold it wrongly calls
        # transient is retried at most OUTAGE_LIMIT, each try starting again
        # from the durable record and rechecking everything, and a write the
        # API may have applied holds at once in _retry_later().
        error = error.__cause__ or error.__context__
    return False


RECOVERY_MODULE = "/srv/homestead_self_data_recovery.py"


def recovery_command(namespace, state):
    """The preview command to run for a held move while Homestead is stopped:
    the worker's status server stays read-only, so recovery is kubectl exec
    into this move's coordinator (docs/data-move-recovery.md). kubectl picks the
    Job's running pod, whichever try that is; an earlier release's coordinator
    is a bare pod with this name."""
    target = A.worker_target(state)
    name = state["plan"]["worker"]["name"]
    action = "return-original" if _goes_back_first(state) else "resume"
    return f"kubectl -n {namespace} exec {'job/' + name if target and target['kind'] == 'Job' else name} -- python3 {RECOVERY_MODULE} --action {action}"


def _goes_back_first(state):
    """Held before any request, with a copy check that only lasts a minute: by the time a
    person reads this it has expired, and resuming could not get past it."""
    return (state["phase"] == "prepare" and not state["journal"]["ref"]["storage_writes"]
            and bool(state.get("plan", {}).get("copy_preflight")))


def recovery_fields(namespace, state):
    """The command for the status view, unless it could only refuse."""
    return {} if _unsettled(state) else {"recovery_command": recovery_command(namespace, state)}


def _unsettled(state):
    return any(e["state"] != "accepted" for e in state["journal"]["ref"]["storage_writes"])


def _ended(text):
    """A message ready for another sentence after it."""
    text = str(text).rstrip()
    return text if text.endswith((".", "!", "?")) else text + "."


def recovery_help(namespace, state):
    if _unsettled(state):
        return (" Recovery needs every request's outcome, so settle this one by hand first: "
                "docs/data-move-recovery.md, \"A request with no recorded outcome\".")
    command = recovery_command(namespace, state)
    if _goes_back_first(state):
        return (f" To review going back, run: {command}, then run it again with --confirm <fingerprint>. "
                "It writes nothing until confirmed. Then start a new move.")
    started = any(e["step"] == "start" for e in state["journal"]["ref"]["storage_writes"])
    return (f" To review recovery, run: {command}" + ("" if started else " (or --action return-original)")
            + ", then run it again with --confirm <fingerprint>. It writes nothing until confirmed.")


def unavailable_status(operation):
    return {"operation": operation, "phase": None, "status": "unknown", "stale": True,
            "message": "The move record cannot be verified right now. No completion is assumed.",
            "checked_at": None, "stages": [], "copy_percent": None,
            "retention_policy": "keep_both_volumes", "requires_review": True, "can_cancel": False}


def progress(anchor, now):
    """Project known facts, never expose the internal journal or invent copy %.

    checked_at is the last verified worker checkpoint, not the time a browser
    requested this view. Missing/stale heartbeats are not 'still running'.
    """
    state = anchor.state
    recovering = state.get("recovery", {}).get("action") == "return-original"
    if recovering and state["phase"] == "done" and state.get("runtime", {}).get("state") != "held":
        writes = state["journal"]["ref"]["storage_writes"]
        # No write at all: held before the stop, so Homestead never stopped.
        if (all(e["state"] == "accepted" for e in writes) and (not writes or any(e["step"] == "recover-start" for e in writes))
                and not any(e["step"] == "start" for e in writes)):
            return {"operation": state["operation"], "phase": "done", "status": "cancelled", "stale": False,
                    "message": "Homestead is ready on its original volume. Both data volumes are retained.",
                    "stages": [], "copy_percent": None, "retention_policy": "keep_both_volumes", "requires_review": False, "can_cancel": False}
    if state.get("setup_aborted"):
        return {"operation": state["operation"], "phase": "prepare", "status": "cancelled", "stale": False,
                "message": "Preparation abandoned. Homestead keeps its original data volume. Both volumes are retained.",
                "stages": [], "copy_percent": None, "retention_policy": "keep_both_volumes", "requires_review": False, "can_cancel": False}
    phase = state["phase"]
    runtime = state.get("runtime", {})
    stamp = runtime.get("checked_at")
    fresh = stamp is not None and -5 <= now - stamp <= 60
    writes = state["journal"]["ref"]["storage_writes"]
    pending = any(w["state"] == "intent" for w in writes)
    uncertain = any(w["state"] not in ("accepted", "intent") for w in writes)
    completion_receipts = {w["step"] for w in writes if w["state"] == "accepted"}
    incomplete_done = phase == "done" and (pending or "pointer_receipt" not in state
        or state.get("copy_receipt", {}).get("state") != "verified"
        or not {"stop", "copy-job", "release-copy", "switch", "start"} <= completion_receipts)
    held = runtime.get("state") == "held" or uncertain or incomplete_done or state.get("copy_receipt", {}).get("state") == "uncertain"
    preparing = "pointer_receipt" not in state
    status = "held" if held else "done" if phase == "done" else "preparing" if preparing else "checking" if pending and fresh else "running" if fresh else "unknown"
    message = (runtime.get("message") if runtime.get("state") == "held" else
               "Completion evidence is incomplete. Review the retained move record before continuing." if incomplete_done else
               "A request has no verified outcome. Nothing will be retried automatically." if held else
               "Waiting for the durable move record. Homestead has not been stopped." if preparing else
               "The worker has not reported recently. The last confirmed stage is shown. Do not assume the move is running." if status == "unknown" else
               "Waiting for confirmation of the current request. It will not be sent again." if pending else
               "Returning Homestead to its original volume. Waiting for the volume to be released and for Homestead to start." if recovering else DESCRIPTIONS[phase])
    help_fields = {}
    if held and not preparing and state.get("plan", {}).get("worker"):
        message = _ended(message) + recovery_help(anchor.namespace, state)
        help_fields.update(recovery_fields(anchor.namespace, state))
    current = A.PHASES.index(phase)
    stages = [{"id": key, "label": label,
               "state": "complete" if i < current or status == "done" else "current" if i == current else "pending"}
              for i, (key, label) in enumerate(STAGES)]
    return {"operation": state["operation"], "phase": phase, "status": status,
            "message": LOG_VIEW.outside(message), "checked_at": stamp, "stale": not fresh and phase != "done",
            "stages": stages, "copy_percent": None, "retention_policy": "keep_both_volumes",
            "requires_review": held, "can_cancel": False, **help_fields}


class Runner:
    def __init__(self, read, send, logs, admit=None, *, namespace, deployment, operation, anchor_uid,
                 worker_uid, clock=time.time, require_setup_receipts=False, pod_uid=None, config=None):
        A._name(namespace); A._name(deployment)
        if not re.fullmatch(r"[a-f0-9]{24}", operation or "") or not anchor_uid or not worker_uid:
            raise Held("The data move worker needs its exact reviewed identities")
        self.read, self.send, self.logs, self.admit = read, send, logs, admit
        self.require_setup_receipts = require_setup_receipts
        self.namespace, self.deployment = namespace, deployment
        self.operation, self.anchor_uid, self.worker_uid = operation, anchor_uid, worker_uid
        # worker_uid is the Job's, the same for every try; pod_uid is this try's.
        self.pod_uid, self.config = pod_uid, config
        self.replacing = False
        self.acting = False  # whether the record names this pod: only then can it hold
        self.retry_reason = None  # why a pod that hasn't taken over is still trying
        self.host_down = None
        self.clock = clock
        self.lock = threading.Lock()
        self.hold = None
        self.held_recovery = None
        self.outage_since = None
        self.start_wait = None
        self._maintenance_active = False

    def maintenance_ready(self):
        # Keep the honest outage page reachable if the API subsequently fails.
        # Never enter service before publication, or stay after verified success.
        try:
            state = self._load().state
            self._maintenance_active = "pointer_receipt" in state and state["phase"] != "done"
        except Exception:
            pass
        return self._maintenance_active

    def _load(self):
        return A.Anchor(self.read, self.send, self.namespace, self.deployment).load(
            operation=self.operation, uid=self.anchor_uid)

    def snapshot(self):
        """Status polling is read-only, including when the API cannot be reached."""
        try:
            anchor = self._load()
            view = progress(anchor, self.clock())
            if self.hold:
                view.update(status="held", message=self.hold, requires_review=True)
                if "pointer_receipt" in anchor.state and anchor.state.get("plan", {}).get("worker"):
                    view.pop("recovery_command", None)
                    view.update(message=_ended(self.hold) + recovery_help(self.namespace, anchor.state),
                                **recovery_fields(self.namespace, anchor.state))
            elif self.retry_reason and view["status"] not in ("done", "cancelled", "held"):
                view.update(message=f"This coordinator has not taken over yet and is retrying: {self.retry_reason}. " + view["message"])
            elif self.host_down and view["status"] not in ("done", "cancelled", "held"):
                view.update(message=self.host_down)
            elif self.replacing and view["status"] not in ("done", "cancelled", "held"):
                view.update(message="A new coordinator is waiting for the previous one to stop. It changes nothing until then. " + view["message"])
            elif self.outage_since is not None and view["status"] != "done":
                view.update(message="The Kubernetes API is not answering. The move tries again and repeats no request. " + view["message"])
            elif (self.start_wait is not None and view["phase"] == "start" and view["status"] != "done"
                    and self.clock() - self.start_wait >= READY_WARN):
                view.update(message=f"Homestead has not become ready on the new volume for {READY_WARN // 60} minutes. Both volumes "
                            "are kept. Check the new pods' logs. The move finishes by itself once they are ready.")
            return view
        except Exception:
            return unavailable_status(self.operation)

    def _save_hold(self):
        try:
            anchor = self._load()
            self.held_recovery = anchor.state.get("recovery", {}).get("review")
            runtime = anchor.state.get("runtime", {})
            if (anchor.state.get("plan", {}).get("worker", {}).get("uid") == self.worker_uid
                    and "pointer_receipt" in anchor.state and runtime.get("state") != "held"
                    # Only the pod the record names has a say over it: not one that
                    # was replaced, and not one that has not taken over.
                    and (self.pod_uid is None or runtime.get("pod_uid") == self.pod_uid)):
                anchor.report(self.worker_uid, self._checked_at(anchor), "held", self.hold, pod_uid=self.pod_uid)
        except Exception:
            # Hold is latched in this process too. A later poll may checkpoint
            # the hold, but cannot continue the move or replay a resource write.
            pass

    def _checked_at(self, anchor):
        # Tries can run on different hosts, whose clocks differ a little; the
        # record's time only moves forward.
        return max(int(self.clock()), anchor.state.get("runtime", {}).get("checked_at", 0))

    @staticmethod
    def _ended(pod, now):
        """Whether a pod can no longer be acting: gone, finished, or past the end of
        its deletion grace (a host that stays down leaves its pod Terminating for
        ever). If it was only cut off, the takeover's write is what fences it."""
        if pod is None or pod.get("status", {}).get("phase") in ("Succeeded", "Failed"):
            return True
        stamp = pod.get("metadata", {}).get("deletionTimestamp")
        if not stamp:
            return False
        try:
            return now >= datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
        except (AttributeError, ValueError):
            return False

    def _acts(self, anchor):
        """One pod of the Job at a time. The record names the one acting, in its
        heartbeat. A retry's new pod waits, reading only, until that one has ended,
        then takes over; losing that write to anyone else just means trying again.
        Everything else it does starts from the durable record, as every tick does,
        so a new process is the same as the next tick, except for a request whose
        outcome nobody recorded: that holds, and is never sent again."""
        if self.pod_uid is None or anchor.state.get("plan", {}).get("worker", {}).get("uid") != self.worker_uid:
            self.acting = True
            return True  # a pod of another Job is refused by the coordinator's own check
        current = anchor.state.get("runtime", {}).get("pod_uid")
        self.acting = current == self.pod_uid
        if self.acting:
            self.replacing = False
            return True
        listed = self.read(f"/api/v1/namespaces/{self.namespace}/pods")
        pods = {p.get("metadata", {}).get("uid"): p for p in listed.get("items", []) if C.owner(p, "Job", self.worker_uid)}
        mine = pods.get(self.pod_uid)
        now = self.clock()
        if (mine is None or mine.get("metadata", {}).get("deletionTimestamp")
                or mine.get("status", {}).get("phase") in ("Succeeded", "Failed")
                or (current is not None and not self._ended(pods.get(current), now))):
            self.replacing = True
            return False
        anchor.take_over(self.pod_uid, now)  # refused or lost: _retry_later, as this pod isn't acting yet
        self.replacing = False
        self.acting = True
        unknown = [e["step"] for e in anchor.state["journal"]["ref"]["storage_writes"] if e["state"] == "intent"]
        # An existing hold keeps its own words: recovery compares them to clear it.
        if unknown and anchor.state.get("runtime", {}).get("state") != "held":
            raise Held(f"The previous coordinator stopped before it recorded what happened to its last request ({unknown[-1]}). "
                       "It will not be sent again.")
        return True

    def tick(self):
        if not self.lock.acquire(blocking=False):
            return self.snapshot()
        try:
            if self.hold:
                try:
                    refreshed = self._load()
                except Exception:
                    return self.snapshot()
                recovery = refreshed.state.get("recovery", {})
                if (refreshed.state.get("runtime", {}).get("state") == "running"
                        and recovery.get("previous_hold") == self.hold
                        and recovery.get("review") and recovery["review"] != self.held_recovery):
                    self.hold = None  # Only an explicit, durable recovery CAS clears this latch.
                else:
                    self._save_hold()
                    return self.snapshot()
            self.retry_reason = None
            try:
                anchor = self._load()
                # Before anything is written: the record, not this pod's environment, says what was reviewed.
                if self.config is not None and "pointer_receipt" in anchor.state and anchor.state.get("setup", {}).get("config") != self.config:
                    self.acting = True  # refused for good, and said on its page; it writes nothing
                    raise Held("This coordinator's settings differ from the move's record, so it changes nothing")
                if "pointer_receipt" in anchor.state and not self._acts(anchor):
                    return self.snapshot()
                if anchor.state.get("runtime", {}).get("state") == "held":
                    self.hold = anchor.state["runtime"]["message"]
                    self.held_recovery = anchor.state.get("recovery", {}).get("review")
                    return self.snapshot()
                if anchor.state["phase"] == "done":
                    return self.snapshot()
                if "pointer_receipt" not in anchor.state:
                    # Setup still owns this record; heartbeat writes would race
                    # its publication CAS. Do not mutate it or stop the app.
                    return self.snapshot()
                if self.require_setup_receipts:
                    from homestead_self_data_bootstrap import complete
                    setup = anchor.state.get("setup")
                    if not setup or not complete(setup) or "admission" not in setup:
                        raise Held("The coordinator has no complete records of its helper setup, so Homestead was not stopped")
                admit = self.admit
                if admit is None:
                    from homestead_self_data_admission import Admitter
                    plan = anchor.state.get("plan", {})
                    admit = Admitter(self.read, self.namespace, plan.get("nodes", []), plan.get("admission"),
                                     handoff=anchor.state, clock=self.clock)
                engine = C.Coordinator(anchor, self.read, self.send, self.logs, admit,
                                       worker_uid=self.worker_uid, clock=self.clock)
                result = engine.step()
                waiting = result["phase"] == "start" and result["message"] == C.READY_WAIT
                self.start_wait = (self.start_wait or self.clock()) if waiting else None
                anchor.report(self.worker_uid, self._checked_at(anchor),
                              "done" if result["phase"] == "done" else "running", result["message"], pod_uid=self.pod_uid)
                self.outage_since = self.host_down = None
            except C.HostDown as error:
                self._host_down(anchor, error.hosts, error.removed)
            except C.FigurePending as error:
                names = _names(error.hosts)
                self._wait_for(anchor, "figure", FIGURE_LIMIT, str(error),
                               f"{names} is back but has no live memory figure yet. Waiting up to {FIGURE_LIMIT // 60} minutes for it.")
            except Held as error:
                if not self._retry_later(error):
                    self.hold = str(error) if 0 < len(str(error)) <= 512 and all(ord(c) >= 32 for c in str(error)) else "The data move needs a recovery review before continuing."
                    self._save_hold()
            except Exception as error:
                if not self._retry_later(error):
                    self.hold = "The data move worker could not confirm its next step. Both volumes are kept. Review it before continuing."
                    self._save_hold()
            return self.snapshot()
        finally:
            self.lock.release()

    def _host_down(self, anchor, hosts, removed=()):
        names = _names(hosts)
        writes = anchor.state["journal"]["ref"]["storage_writes"]
        if A.stop_check_expired(anchor.state, self.clock()):
            # This move can never stop Homestead now: no wait can help it.
            self.host_down = None
            self.hold = (f"{names} is down, and this move's copy check has expired, so it cannot stop Homestead now. Homestead was not "
                         "stopped. Go back to the original volume, which writes nothing and does not need that host.")
            self._save_hold()
            return None
        if _goes_back_first(anchor.state):
            return self._wait_for(anchor, "host", None, None,
                f"{names} is down. Homestead has not been stopped. The move can go on only if it is back within about a minute, "
                "while its copy check lasts; after that it holds, and the way out is going back.")
        if any(e["step"] in ("start", "recover-start") for e in writes):
            return self._wait_for(anchor, "host", None, None,
                f"{_names(removed)} was removed. The move has passed the point where it can stop, so it waits with no limit: "
                "Homestead's pod on it leaves Kubernetes by itself and a new one carries on."
                if len(removed) == len(hosts) else
                f"{_names([h for h in hosts if h not in removed])} is down. The move has passed the point where it can stop, so it waits with no limit and "
                "carries on when it is back. " + (
                    f"{_names(removed)} was removed: Homestead's pod on it leaves Kubernetes by itself and a new one carries on."
                    if removed else "Bring it back. If it does not come back, see docs/data-move-recovery.md, "
                    "\"A host that never comes back\"."))
        self._wait_for(anchor, "host", HOST_LIMIT,
            f"{names} has been down for {HOST_LIMIT // 60} minutes, so the move stopped waiting. Nothing was forced and "
            "both volumes are retained. Bring it back, or go back to the original volume unless that is on it too.",
            f"{names} is down. The move waits for it and continues when it is back. After {HOST_LIMIT // 60} minutes, it holds for a review.")

    def _wait_for(self, anchor, key, limit, held, waiting):
        """Sent nothing; every check runs again next tick. The start is in the record, so
        a new coordinator keeps the clock, and the heartbeat goes on so the page is live."""
        now = int(self.clock())
        started = anchor.state.get("waits", {}).get(key)
        if limit is not None and started is not None and now - started >= limit:
            self.host_down = None
            self.hold = held
            self._save_hold()
            return
        self.host_down = waiting
        self.outage_since = None  # the API answered: this is not an outage going on
        try:
            if started is None:
                anchor.wait_started(key, now)
            anchor.report(self.worker_uid, self._checked_at(anchor), "running", self.host_down, pod_uid=self.pod_uid)
        except Exception:
            pass  # the next tick writes again from a fresh read

    def _retry_later(self, error):
        """True when this tick failed only because the API did not answer.

        The next tick starts again from the durable record, as every tick
        does, so nothing is repeated: a write the API may have applied is in
        the journal as uncertain, and that holds at once. An outage longer
        than OUTAGE_LIMIT holds too, saying so.

        A pod the record doesn't name never holds: it could not write that, recovery
        could not see it, and nothing could clear it. It keeps trying to take over."""
        if self.pod_uid is not None and not self.acting:
            if transient(error) and self.outage_since is None:
                self.outage_since = self.clock()
            cause = error.__cause__ or error.__context__
            code = error.code if isinstance(error, urllib.error.HTTPError) else getattr(cause, "code", None)
            self.retry_reason = (f"the Kubernetes API answered {code}" if code else "the Kubernetes API is not answering" if transient(error)
                                 else str(error)[:200] if isinstance(error, Held) else "its next step could not be verified")
            return True
        if not transient(error):
            return False
        try:
            writes = self._load().state["journal"]["ref"]["storage_writes"]
            if any(e["state"] != "accepted" for e in writes):
                return False
        except Exception:
            pass  # still unreachable; the journal is read again next tick
        now = self.clock()
        if self.outage_since is None:
            self.outage_since = now
        if now - self.outage_since < OUTAGE_LIMIT:
            return True
        self.hold = (f"The Kubernetes API did not answer for {OUTAGE_LIMIT // 60} minutes, so the move stopped here. "
                     "Both volumes are kept. Review the move before continuing.")
        self._save_hold()
        return True

    def run(self, stop, interval=5):
        """Bounded ticks; Event.wait allows immediate worker shutdown."""
        if not 1 <= interval <= 30:
            raise ValueError("Worker poll interval must be between one and 30 seconds")
        while not stop.is_set():
            self.tick()
            stop.wait(interval)


def status_server(address, runner, token_digest, *, maintenance=False):
    """Read-only, operation-scoped capability, independent of login/account data.

    Setup returns the random status token once to the authorized browser and
    mounts only its SHA-256 digest in this helper. Tokens must be sent in an
    Authorization header, never a URL. This grants no console or mutation rights.
    """
    A._hash(token_digest)

    class Handler(HTTP.LimitedHandler):
        server_version = "Homestead data move"
        sys_version = ""
        timeout = PAGE_SECONDS
        # No body is ever read. A page still open that tries to save hears 405, whatever its size.
        max_body = 8 * 1024 * 1024
        policy = RESPONSE_HEADERS.own_page()

        def log_message(self, *_):
            pass  # no request URLs or credentials in helper logs

        def end_headers(self):
            # Refusals and errors included; only the empty 503 for a connection over
            # PAGE_CONNECTIONS goes without. Not told to stay on HTTPS: only server.py
            # decides that, and a browser keeps what Homestead told it before.
            for name, value in RESPONSE_HEADERS.security(False, self.policy, "no-referrer"):
                self.send_header(name, value)
            super().end_headers()

        def answer(self, code, value, content_type="application/json; charset=utf-8"):
            body = (value if isinstance(value, str) else json.dumps(value, separators=(",", ":"))).encode()
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self.wfile.write(body)

        def do_GET(self):
            if maintenance and self.path in ("/", "/settings", "/settings/", "/index.html", "/api/self/data/handoff/" + runner.operation + "/view"):
                page = maintenance_page(runner.operation)
                self.policy = RESPONSE_HEADERS.own_page(page)
                return self.answer(200, page, "text/html; charset=utf-8")
            if self.path == "/healthz":
                # Only means the progress server answers, never app readiness.
                return self.answer(200, {"service": "data-move-progress"})
            if self.path == "/readyz":
                return self.answer(200 if runner.maintenance_ready() else 503, {"service": "data-move-progress"})
            if self.path not in ("/api/self/data/handoff/" + runner.operation, "/identity"):
                return self.answer(404, {"error": "Not found"})
            values = self.headers.get_all("Authorization") or []
            token = values[0][7:] if len(values) == 1 and values[0].startswith("Bearer ") else ""
            if not values and maintenance:
                try:
                    cookies = SimpleCookie(); cookies.load(self.headers.get("Cookie", ""))
                    token = cookies[COOKIE.NAME].value if COOKIE.NAME in cookies else ""
                except Exception:
                    token = ""
            if not re.fullmatch(r"[a-f0-9]{64}", token) or not hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), token_digest):
                return self.answer(401, {"error": "This move's status token is required"})
            if self.path == "/identity":
                return self.answer(200, {"operation": runner.operation, "anchor_uid": runner.anchor_uid, "worker_uid": runner.worker_uid})
            view = runner.snapshot()
            return self.answer(503 if view["status"] == "unknown" else 200, view)

        def do_POST(self):
            return self.answer(405, {"error": "This endpoint only reports progress"})

        do_PUT = do_PATCH = do_DELETE = do_POST

    class Server(HTTP.BoundedHTTPServer):
        allow_reuse_address = False

    return Server(address, Handler, max_connections=PAGE_REQUESTS, max_open=PAGE_CONNECTIONS)


def maintenance_page(operation):
    """Self-contained outage page: no volume, CDN, account data or new login."""
    if not re.fullmatch(r"[a-f0-9]{24}", operation): raise ValueError("Invalid operation")
    return '''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Moving data · Homestead</title><style>
:root{color-scheme:dark;font:16px system-ui;background:#101115;color:#eceef3}body{margin:0;padding:24px;display:grid;min-height:85vh;place-items:center}
main{box-sizing:border-box;width:min(100%,560px);padding:clamp(22px,5vw,40px);border:1px solid #343640;border-radius:24px;background:#191a20}
h1{font-size:26px;margin:0 0 14px}p{line-height:1.55;color:#bfc2cd}li{padding:9px 0}li[data-state=pending]{color:#737782}li[data-state=current]{color:#72ddb1}a{color:#72ddb1}
button{font:inherit;padding:12px 18px;border:1px solid #616571;border-radius:12px;background:#eceef3;color:#17191d;cursor:pointer}button:disabled{opacity:.5;cursor:wait}
</style><main><h1>Moving Homestead data</h1><p id="message" role="status">Checking progress…</p><ol id="stages"></ol>
<p>Both volumes are retained. You can leave this page open; it will reconnect automatically.</p><button id="abandon" hidden>Keep original volume</button><p id="error" role="alert" hidden></p><a id="return" href="/settings" hidden>Return to Homestead</a></main>
<script>
document.querySelector('#abandon').onclick=async function(){this.disabled=true;const error=document.querySelector('#error');error.hidden=true;
try{const r=await fetch('/api/self/data/abandon',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-Homestead-Auth':'1'},body:JSON.stringify({operation:'OPERATION'})});const result=await r.json();if(!r.ok)throw Error(result.error||'Recovery needs an administrator session.');location.replace('/settings')}
catch(e){error.textContent=e.message;error.hidden=false;this.disabled=false}};
async function refresh(){try{const r=await fetch('/api/self/data/handoff/OPERATION',{credentials:'same-origin',cache:'no-store'});
if(r.status===401||r.status===403){document.querySelector('#message').textContent='Open the browser where you confirmed this move to view its progress. No new login is needed.';return;}
const s=await r.json().catch(()=>({}));if(!s.operation)throw Error(s.error||'');document.querySelector('#message').textContent=s.message;
document.querySelector('#abandon').hidden=s.can_abandon!==true;document.querySelector('#return').hidden=s.live!==true;
document.querySelector('#stages').replaceChildren(...(s.stages||[]).map(x=>{const li=document.createElement('li');li.textContent=x.label;li.dataset.state=x.state;return li}));
if(s.status==='done'||s.status==='cancelled'){document.querySelector('#return').hidden=false;setTimeout(()=>location.replace('/settings'),5000);return;}}
catch(e){document.querySelector('#message').textContent=(e.message?'Homestead says: '+e.message+' - trying again. ':'Reconnecting… Homestead may be restarting. ')+'The last shown stage is not confirmation of completion.'}setTimeout(refresh,3000)}refresh();
</script></html>'''.replace("OPERATION", operation)
