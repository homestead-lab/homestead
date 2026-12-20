"""Homestead's own cookies: their names, as a browser sends them and is given them.

Over HTTPS the session, the known-browser and the cluster cookie have a __Host-
name. A browser takes one only from Homestead's own address over HTTPS, so no
neighbouring hostname and no plain-HTTP page can put another in its place. Over
plain HTTP, the usual way on a home network, browsers refuse that prefix, so the
plain name stays. It is always accepted: linked Homesteads send it, and a
session from before this has nothing else.

A session signed in over HTTPS gets both names at first. During an update a copy
on the release before may answer the next request, and it knows the plain one
only. When the session is extended, hours later, the plain one is cleared
(homestead_routes.cookie_lines).
"""

PREFIX = "__Host-"
SESSION, BROWSER, CLUSTER = "homestead_session", "homestead_browser", "homestead_cluster"
OWN = (SESSION, BROWSER, CLUSTER)
NEW = (BROWSER,)        # no release before knows it, so over HTTPS it has no plain copy
# What read() gives for a session sent twice with two values: no token, and the
# sign-in route can tell the person why they do not stay signed in.
TWO_SESSIONS = "\x00two"
CLEAR_THEM = ("This browser holds two Homestead sign-in cookies, so it cannot stay signed in. "
              "Clear the cookies for this site, then sign in again.")


def _all(header):
    """name: every value sent under it, in order."""
    out = {}
    for part in (header or "").split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            out.setdefault(k, []).append(v)
    return out


def read(header, usable=None):
    """name: value for each cookie in a Cookie header. One of Homestead's own is
    under its plain name here, whichever it came by; the __Host- one wins. Two
    different values under one name are from two places, and neither is taken
    (a session then reads TWO_SESSIONS).

    usable(token) says whether a session still holds. When the __Host- session
    no longer does and the plain one does, the plain one is taken: a copy on the
    release before signed this browser in again, and it sets that name only. A
    plain cookie is taken anyway when there is no __Host- one."""
    sent = _all(header)
    out = {name: values[-1] for name, values in sent.items()}
    for name in OWN:
        host, plain = set(sent.get(PREFIX + name, ())), set(sent.get(name, ()))
        values = host or plain
        out.pop(PREFIX + name, None)
        out.pop(name, None)
        if (name == SESSION and usable and len(host) == 1 and len(plain) == 1 and host != plain
                and not usable(next(iter(host))) and usable(next(iter(plain)))):
            values = plain
        if len(values) == 1:
            out[name] = values.pop()
        elif values and name == SESSION:
            out[name] = TWO_SESSIONS
    return out


def carried(header, name):
    """(sent under its __Host- name, sent under its plain one)."""
    sent = _all(header)
    return PREFIX + name in sent, name in sent
