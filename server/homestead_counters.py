"""Counters for /metrics (#1793): what failed since this copy of Homestead
started - jobs by kind, Kubernetes API requests by status, notifications by
channel - and every answer it sent, by class. homestead_metrics shows them
as Prometheus counters; Prometheus reads a restart as a counter going back
to zero, so nothing is kept across one.

Each copy counts what it did itself: a job's failure by the copy whose write
recorded it, a request by the copy that answered it. Label values are short
fixed words - a job kind, a status code, a class, a channel - never an app,
host, address or message. Anything else is counted as "other", and so is a
new value past MAX_VALUES in one family, so a damaged store or a strange
answer cannot grow the page without end. Every value known up front is shown
at 0 from the start (FIXED, SEEDED, known()): Prometheus' increase() needs a
sample before the first count, or it misses it.

Standard library only, and no Homestead module, so the HTTP layer, the
Kubernetes client and the job store can all count without an import cycle."""
import re
import threading

FAILED_JOBS = "homestead_jobs_failed_total"
KUBE_ERRORS = "homestead_kube_api_errors_total"
RESPONSES = "homestead_http_responses_total"
FAILED_NOTIFICATIONS = "homestead_notifications_failed_total"

LABEL = {FAILED_JOBS: "kind", KUBE_ERRORS: "code", RESPONSES: "class", FAILED_NOTIFICATIONS: "channel"}
# Families whose every value is known: each is shown from the start, at 0.
FIXED = {RESPONSES: ("1xx", "2xx", "3xx", "4xx", "5xx"),
         FAILED_NOTIFICATIONS: ("alert_webhook", "app_webhook", "push")}
NO_ANSWER = "none"      # a Kubernetes request that got no answer: refused, timed out, cut off
# Shown at 0 from the start, though others may come: a series that is born at 1 is
# missed by increase() and rate(), which need a sample before the first count.
SEEDED = {KUBE_ERRORS: (NO_ANSWER, "401", "403", "404", "409", "429", "500", "502", "503", "504")}
OTHER = "other"
MAX_VALUES = 128
_WORD = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")

_lock = threading.Lock()
_counts = {family: dict.fromkeys(SEEDED.get(family, ()), 0) for family in LABEL}


def add(family, value):
    """One more for value in family (one of LABEL)."""
    value = str(value)
    with _lock:
        counts = _counts[family]
        if (not _WORD.fullmatch(value) or family in FIXED and value not in FIXED[family]
                or value not in counts and len(counts) >= MAX_VALUES):
            value = OTHER
        counts[value] = counts.get(value, 0) + 1


def known(family, values):
    """Values family may count, shown at 0 until they do (job kinds, from the
    code's registries and the store): see SEEDED."""
    with _lock:
        counts = _counts[family]
        for value in map(str, values):
            if _WORD.fullmatch(value) and value not in counts and len(counts) < MAX_VALUES:
                counts[value] = 0


def job_failed(kind):
    add(FAILED_JOBS, kind)


def kube_error(code=None):
    """A Kubernetes request that ended in an error answer (its status) or none."""
    add(KUBE_ERRORS, NO_ANSWER if code is None else code)


def response(code):
    add(RESPONSES, f"{int(code) // 100}xx")


def notification_failed(channel):
    add(FAILED_NOTIFICATIONS, channel)


def samples():
    """[(family, {label: value}, count)], every family, fixed values first."""
    with _lock:
        out = []
        for family, label in LABEL.items():
            counts = {**dict.fromkeys(FIXED.get(family, ()), 0), **_counts[family]}
            out += [(family, {label: value}, count) for value, count in counts.items()]
        return out
