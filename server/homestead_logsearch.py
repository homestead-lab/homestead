"""Search the logs of every app at once, without running Loki.

Each running pod of the apps chosen - every app when none is - is asked for
its log lines of the last while (Kubernetes keeps what kubelet still holds:
the current container's, and the one before a restart), and the lines that
match are returned newest first, with the app, pod and container they came
from. Several pods are asked at once; everything is capped - pods asked,
bytes per container, line length, matches returned - and the answer says when
a cap was reached, so a search is never quietly incomplete. Every match is
counted, but only the newest MAX_MATCHES are kept while reading (_Newest).

Plain text matching by default; a regular expression on request, refused when
it could take ages to run (a repeated group holding a repeat or a choice).
That check is by shape and lets some slow ones through (`^(x?){40}x{40}$`),
and Python cannot stop a regular expression mid-match in a thread, so an
expression is matched in a child process (run_regex), one at a time, within
REGEX_SECONDS of matching for the whole search (a child's start-up is free).
Each container's newest lines go first; when the time runs out the child is killed, what it matched so far is kept,
and the answer names the apps that were only partly searched ("cut"). A role
that reads logs with passwords hidden has a limit (SHOWN_SECONDS) for any search,
and its searches take turns among themselves (_turn), never with those of a
role that reads logs as written.
"""
import contextlib
import heapq
import json
import re
import select
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

MAX_PODS = 60
MAX_BYTES = 2 * 1024 * 1024        # per container
MAX_LINE = 2000
MAX_MATCHES = 500
REGEX_SECONDS = 10                 # matching time an expression may take, per search
SHOWN_SECONDS = 5                  # the same for a role that reads hidden lines, hiding them included
TURN_SECONDS, TURNS = 15, 5        # its searches wait this long for their turn, this many at most
READY_SECONDS = 5                  # a child not up by then could not be run
STARTUP_FREE = 2                   # seconds of a child's start-up not charged to the search; the rest is
READERS = 2                        # containers read at once: each log held is some 12 MiB of memory, and a
                                   # viewer's and an operator's search can run together
WINDOWS = {"15m": 900, "1h": 3600, "6h": 21600, "24h": 86400}
_SLOW = re.compile(r"\([^)]*[*+|][^)]*\)\s*[*+{]")   # (a+)+, (a|aa)* and the like
_ONE_AT_A_TIME = threading.Lock()   # each search reads up to MAX_PODS x MAX_BYTES
_turns, _turn_ended = [], threading.Condition()
_STAMP = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z) (.*)$")


def stamp_key(stamp):
    """A kubelet timestamp as something that sorts in time order. As text it
    does not: trailing zeros are trimmed, so ...05.1Z (100 ms) sorts after
    ...05.12Z, a "Z" being above any digit (#1732). "" sorts first."""
    whole, _, fraction = str(stamp or "").rstrip("Z").partition(".")
    return whole, int((fraction + "000000000")[:9]) if fraction.isdigit() else 0


def matcher(query, regex=False, case=False):
    """A function telling whether a line matches; ValueError for a bad query."""
    query = str(query or "")
    if not query.strip():
        raise ValueError("type something to search for")
    if len(query) > 200:
        raise ValueError("a search is at most 200 characters")
    if regex:
        if _SLOW.search(query):
            raise ValueError("That expression repeats a group that holds a repeat or a choice. It can take a very long time to run, so simplify it.")
        try:
            pattern = re.compile(query, 0 if case else re.I)
        except re.error as error:
            raise ValueError(f"that is not a valid regular expression: {error}") from None
        return lambda line: bool(pattern.search(line))
    needle = query if case else query.lower()
    return (lambda line: needle in line) if case else (lambda line: needle in line.lower())


# The child that matches an expression: the query and lines on stdin; on
# stdout "r" once it is up (the time limit starts then, not before), then
# "m <i>" for each matching line and "c <n>" once the first n lines are
# checked, flushed every 256 lines or 0.1 s, so a kill loses at most those.
# Run with -I: no site, no cwd.
_CHILD = ("import json,re,sys,time\n"
          "sys.stdout.write('r\\n');sys.stdout.flush()\n"
          "d=json.load(sys.stdin)\n"
          "p=re.compile(d['q'],0 if d['c'] else re.I)\n"
          "o=sys.stdout;t=time.monotonic();k=0\n"
          "for i,l in enumerate(d['l']):\n"
          " if i-k>=256 or time.monotonic()-t>=0.1:\n"
          "  o.write('c %d\\n'%i);o.flush();k=i;t=time.monotonic()\n"
          " if p.search(l):o.write('m %d\\n'%i)\n"
          "o.write('c %d\\n'%len(d['l']));o.flush()\n")


class NotUp(ValueError):
    """The child did not come up; .spent is the time waited for it."""

    def __init__(self, spent=0.0):
        super().__init__("the expression could not be run")
        self.spent = spent


def run_regex(lines, query, case, limit):
    """(indexes of the lines that match, how many lines were checked), the
    expression run in a child process killed after `limit` seconds of
    matching (its start-up, about 0.1 s, is not counted): fewer checked than
    given means the time ran out. ValueError when it cannot run."""
    hits, checked, _spent = _run(lines, query, case, limit)
    return hits, checked


def _run(lines, query, case, limit):
    """run_regex, and the seconds the matching took, start-up left out."""
    if not lines or limit <= 0:
        return [], 0, 0.0
    payload = json.dumps({"q": query, "c": bool(case), "l": list(lines)})
    try:
        child = subprocess.Popen([sys.executable, "-I", "-c", _CHILD], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    except OSError:
        raise ValueError("the expression could not be run") from None
    killed = False
    try:
        asked = time.monotonic()
        if not select.select([child.stdout], [], [], READY_SECONDS)[0] or child.stdout.readline() != "r\n":
            raise NotUp(time.monotonic() - asked)
        began = time.monotonic()           # the child is up: the limit starts here
        late = max(0.0, began - asked - STARTUP_FREE)   # a start-up this slow is charged
        try:
            out, _ = child.communicate(payload, timeout=limit)
        except subprocess.TimeoutExpired:
            child.kill()
            out, _ = child.communicate()   # what it wrote before the kill
            killed = True
        spent = time.monotonic() - began
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        for pipe in (child.stdin, child.stdout):
            with contextlib.suppress(OSError, ValueError):
                pipe.close()
    if not killed and child.returncode != 0:
        raise ValueError("the expression could not be run")
    hits, checked = _child_rows(out)
    return hits, min(checked, len(lines)), spent + late


def _child_rows(out):
    """(matching indexes, lines checked) from what the child wrote: whole rows
    only, as a kill can cut the last one; no match past the last check."""
    hits, checked = [], 0
    rows = out.split("\n")[:-1]        # the part after the last newline is cut, or empty
    for row in rows:
        kind, _, n = row.partition(" ")
        if not n.isdigit():
            break
        if kind == "c":
            checked = int(n)
        elif kind == "m":
            hits.append(int(n))
    return [i for i in hits if i < checked], checked


def targets(workloads, apps=None):
    """(ns, app, pod, container) for each running app container of the chosen apps."""
    chosen = {tuple(a.split("/", 1)) for a in apps or [] if "/" in a}
    out = []
    for w in workloads or []:
        if chosen and (w.get("ns"), w.get("name")) not in chosen:
            continue
        if not chosen and w.get("platform"):
            continue
        for pod in w.get("pods") or []:
            if pod.get("phase") != "Running":
                continue
            names = [c.get("name") for c in pod.get("containers") or [] if c.get("kind", "app") == "app" and c.get("name")]
            for name in names or [""]:
                out.append((w["ns"], w["name"], pod["name"], name))
    return out


def search(workloads, query, read, window="1h", apps=None, regex=False, case=False, now=None, shown=None, who=""):
    """Matching lines, newest first. read(ns, pod, container, since_seconds,
    limit_bytes) returns that container's log text with timestamps. shown,
    when given, is a line as the person asking reads it (homestead_log_view):
    every line is put through it, newest first, and the text as shown is
    matched. That and the matching share SHOWN_SECONDS, and who asks waits
    for a turn (exclusive)."""
    match = matcher(query, regex, case)
    since = WINDOWS.get(window)
    if not since:
        raise ValueError("choose 15m, 1h, 6h or 24h")
    limit = REGEX_SECONDS if shown is None else min(SHOWN_SECONDS, REGEX_SECONDS)
    with exclusive(None if shown is None else who or ""):
        return _search(workloads, match, since, read, window, apps, now,
                       _Budget(query, case, limit) if regex or shown is not None else None, regex=regex, shown=shown,
                       limit=limit)


class _Budget:
    """One search's seconds (limit) of expression matching, and of putting
    lines as the person asking reads them, one container at a time: a thread
    waiting for its turn spends none of it, and once it is spent nothing
    more is started."""

    def __init__(self, query, case, limit=None):
        self.query, self.case, self.lane = query, case, threading.Lock()
        self.left = REGEX_SECONDS if limit is None else limit

    def run(self, lines):
        with self.lane:
            try:
                hits, checked, spent = _run(lines, self.query, self.case, self.left)
            except NotUp as error:
                self.left -= error.spent   # waiting for a child that never came up is spent time
                raise
            self.left -= spent             # matching time, and start-up beyond STARTUP_FREE
            return hits, checked

    def shown(self, lines, show, match=None):
        """(the first of lines, each as show(line) and cut to MAX_LINE, that
        the time left is enough for; the indexes of those that match)."""
        out, hits = [], []
        with self.lane:
            began = time.monotonic()
            for line in lines:
                if time.monotonic() - began >= self.left:
                    break
                out.append(show(line)[:MAX_LINE])     # before it is cut: a cut never shows more
                if match is not None and match(out[-1]):
                    hits.append(len(out) - 1)
            self.left -= time.monotonic() - began
        return out, hits


class _Newest:
    """The newest `most` rows of those added, whatever order the containers
    end in, and how many were added. Rows of one time stay in the order of
    their container and, within it, of the rows given."""

    def __init__(self, most):
        self.most, self.total, self.lane = most, 0, threading.Lock()
        self._heap = []                # the row to give up first is at the top

    def add(self, nth, stamps, row):
        """Matches of the nth container: the time of each, and row(i), which
        makes the i-th one's row and is asked only for one that is kept."""
        with self.lane:
            self.total += len(stamps)
            for i, at in enumerate(stamps):
                rank = (stamp_key(at), -nth, -i)
                if len(self._heap) < self.most:
                    heapq.heappush(self._heap, (rank, row(i)))
                elif rank > self._heap[0][0]:
                    heapq.heapreplace(self._heap, (rank, row(i)))

    def rows(self):
        return [row for _rank, row in sorted(self._heap, key=lambda kept: kept[0], reverse=True)]


@contextlib.contextmanager
def exclusive(who=None):
    """One log search at a time, shared with whatever else reads logs on
    someone's request (a log alert's preview): it refuses at once rather
    than queueing behind a running search. For someone whose role reads
    hidden lines, who names them and they take turns instead (_turn)."""
    if who is not None:
        with _turn(who):
            yield
        return
    if not _ONE_AT_A_TIME.acquire(blocking=False):
        raise ValueError("Another log search is running. Try again in a moment.")
    try:
        yield
    finally:
        _ONE_AT_A_TIME.release()


@contextlib.contextmanager
def _turn(who):
    """One at a time, in the order they asked, each person at most once: one
    who searches again and again is behind everyone already waiting. Refused
    after TURN_SECONDS, or when TURNS are running and waiting."""
    with _turn_ended:
        if who in _turns:
            raise ValueError("Your earlier log search is still running. Try again in a moment.")
        if len(_turns) >= TURNS:
            raise ValueError("Several log searches are running. Try again in a moment.")
        _turns.append(who)
    try:
        with _turn_ended:
            if not _turn_ended.wait_for(lambda: _turns[0] == who, TURN_SECONDS):
                raise ValueError("Another log search is running. Try again in a moment.")
        yield
    finally:
        with _turn_ended:
            _turns.remove(who)
            _turn_ended.notify_all()


def _search(workloads, match, since, read, window, apps, now, budget=None, regex=False, shown=None,
            limit=REGEX_SECONDS):
    every = targets(workloads, apps)
    asked, skipped = every[:MAX_PODS], max(0, len(every) - MAX_PODS)
    errors, full, cut = [], [], []
    newest = _Newest(MAX_MATCHES)

    def one(nth, target):
        ns, app, pod, container = target
        try:
            text = read(ns, pod, container, since, MAX_BYTES)
        except Exception as error:
            errors.append(f"{app} ({pod}): {str(error)[:120]}")
            return
        if len(text) >= MAX_BYTES:
            full.append(app)
        lines = []
        for raw in text.splitlines():
            stamp = _STAMP.match(raw)
            at, line = (stamp.group(1), stamp.group(2)) if stamp else ("", raw)
            lines.append((at, line if shown is not None else line[:MAX_LINE]))
        if budget is not None:
            lines.reverse()            # newest first: a cut keeps the newest
        partly = False
        if shown is not None:
            seen, hits = budget.shown([line for _at, line in lines], shown, None if regex else match)
            partly = len(seen) < len(lines)
            lines = [(at, line) for (at, _line), line in zip(lines, seen)]
        if shown is None and not regex:
            hits = [i for i, (_at, line) in enumerate(lines) if match(line)]
        elif regex:
            try:
                hits, checked = budget.run([line for _at, line in lines])
            except ValueError as error:
                errors.append(f"{app} ({pod}): {error}")
                return
            partly = partly or checked < len(lines)
        if partly:
            cut.append(app)
        newest.add(nth, [lines[i][0] for i in hits], lambda k: {
            "at": lines[hits[k]][0], "ns": ns, "app": app, "pod": pod, "container": container, "line": lines[hits[k]][1]})

    with ThreadPoolExecutor(max_workers=READERS) as pool:
        list(pool.map(one, range(len(asked)), asked))      # an exception in one is raised here
    return {"matches": newest.rows(), "total": newest.total, "truncated": newest.total > MAX_MATCHES,
            "asked": len(asked), "skipped_pods": skipped, "errors": errors, "capped": sorted(set(full)),
            "cut": sorted(set(cut)), "cut_seconds": limit,
            "window": window, "searched_at": round(now or time.time())}
