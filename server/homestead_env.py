"""Number settings read from the environment (#1733).

A typo in one (SESSION_TTL_HOURS=12h) used to raise ValueError while the
server imported, so the pod crash-looped with a bare "invalid literal for
int()" and nothing to say which variable. number() stops Homestead instead,
with one line naming the variable, what it holds and what it must be: a
session length is a security setting, so starting on the default when someone
meant another value is worse than not starting.
"""
import os
import re


def number(name, default, unit="", environ=None, minimum=1, maximum=None):
    """The whole number name holds, default when it is unset or empty; a value
    that is not a whole number of at least minimum stops Homestead (SystemExit:
    one line on stderr). Every number setting so far is a length, a count or a
    port, where 0 makes no sense (SESSION_TTL_HOURS=0 would end every session at
    once), so minimum is 1 unless a caller says; maximum, when given, is the
    largest value allowed (65535 for a port)."""
    raw = (os.environ if environ is None else environ).get(name, "")
    if not raw.strip():
        return default
    digits = raw.strip()
    if not re.fullmatch(r"[0-9]+", digits) or int(digits) < minimum or (
            maximum is not None and int(digits) > maximum):
        what = f"a whole number of {unit}" if unit else "a whole number"
        bounds = f"from {minimum} to {maximum}" if maximum is not None else f"at least {minimum}"
        shown = re.sub(r"[\x00-\x1f\x7f]", "?", raw[:40])  # one line, whatever it holds
        raise SystemExit(f'Homestead did not start: {name} is "{shown}". '
                         f'It must be {what}, {bounds}, such as {default}.')
    return int(digits)
