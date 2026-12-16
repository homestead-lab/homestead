"""Start-up checks tried again until they get an answer (#1733).

Homestead brings its own role, the node probe and its update strategy up to
the release once, as it starts. When the Kubernetes API was slow or erroring
then - a cluster starting after a power cut, say - each was tried once and
left: an upgraded Homestead could run with the last release's probe scripts
and role until its next restart, and Settings could show the permissions
command when nothing was wrong.

settle() runs a check until it answers True (a definite answer: current,
updated, absent, or a refusal that will not change), waiting FIRST seconds
after the first miss and twice as long after each one after, up to MOST. A
check that raises counts as a miss. The first miss is logged; the rest are
quiet until the check settles, which the check itself logs.
"""
import time

FIRST = 30
MOST = 600


def settle(name, check, sleep=None):
    """Run check() until it answers True; name is what the log line calls it."""
    wait = FIRST
    while True:
        try:
            if check():
                return
            why = "no answer yet"
        except Exception as error:
            why = (str(error) or type(error).__name__)[:120]
        if wait == FIRST:
            print(f"{name}: not checked ({why}); trying again, first in {FIRST} s", flush=True)
        (sleep or time.sleep)(wait)
        wait = min(wait * 2, MOST)
