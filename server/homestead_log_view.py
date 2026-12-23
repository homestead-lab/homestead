"""What a role that may not edit apps reads of their logs.

Apps print what they were started with: connection strings, tokens, a
password on a command line. A role that may save an app's Edit form
(POST /api/edit, an operator) sees those values there anyway, so it reads
logs as the app wrote them. A role below it reads:

- no log of a system namespace (Homestead's list of them, and every name
  homestead_namespaces counts as one): their parts print how the cluster
  was set up;
- every line with the known password and token forms hidden (line()):
  - addresses as Resources shows them (homestead_value_masks): the login
    and credentials of "postgres://user:pass@db/x" and the like;
  - the value of a key that names a password or token (names_a_secret(),
    which counts a variable's name as the Edit form does,
    homestead_env_secrets.SECRETISH, and more names besides: SMTP_PASS1,
    REDIS_AUTH, WG_PSK, CREDS): password=x, "token": "x" (also in JSON
    escaped inside a text), "password": {"value": "x"}, DBPASS=x,
    Password=x in a .NET or ODBC string, --db-password x (also as an
    argument list, "--db-password", "x"), password "x", <password>x</password>,
    a variable written as {"name": "DB_PASSWORD", "value": "x"}; after
    Cookie: and an Authorization scheme of several parts, the rest of the line;
  - the word after Bearer, Basic or Token in an Authorization header, and
    after Bearer or Basic elsewhere when it does not look like prose;
  - tokens known by their own look (KNOWN: GitHub, AWS key ids, JWTs, ...);
  - a login without a scheme before "@": "user:pass@db.example.com:5432",
    and curl's -u user:pass;
  - a private key written on one line (blocks()).

One rule for every place a log reaches a person or an agent: the Logs view,
the search across apps, a log alert's try, container diagnostics (with the
last lines kept from a restart) and the output of Homestead's own jobs. A
search or a try matches the text as shown. The log alerts themselves (the
leader's rounds) match the text as written: they hold counts, never lines.

The Edit form and the history of changes show such a role an app's settings
by the same rule: form() and changes(). So does an object in Resources
(homestead_resource_view).

What Kubernetes says of a pod, a volume or an app (message()) often ends
with what the app printed. Those lists are read once for everyone, so it is
hidden by the same rule for every role. What the app printed an operator
reads whole in its logs; what Kubernetes itself said (a failed mount, pull
or probe) is in the object's events in Resources, while they are kept.

Left as written, on purpose: an image digest, a package version
(npm:lodash@4.17.21), "from:bob@example.com", a systemd unit, a time before
"@"; PWD, the working directory; a value that is a word for a state (true,
none, "not found"); and a count (tokens: 512), unless its name is written as
a variable (MAX_TOKENS=512), which the Edit form hides too.

Out of scope: base64 blobs, a credential in prose ("the password is x"), a
value that goes on after a space without quotes, one printed over several
lines (but a private key's block in a setting or a seed file is hidden
whole), one under a key that says nothing of it (key=x, -p x),
and a login without a scheme whose password holds a "/". A line with
nothing to hide is left exactly as written.

The whole text is read first, then masked line by line, so a value is never
split between two pieces. Every rule is linear in the length of a line, and
at most LINE_MAX of a line is looked at (the rest is left out, and the line
says so): anyone who can run an app writes its log. What is masked, and in
what order, never depends on what was searched for."""
import copy
import hashlib
import json
import re
import secrets
import sys
import threading
import time

import homestead_env_secrets as ENVSEC
import homestead_value_masks as MASKS

HIDDEN = MASKS.HIDDEN
SAVE = ("POST", "/api/edit")
# Where a key that may name a secret is: names_a_secret() decides.
HINT = re.compile(r"(?i)pass|pwd|pw|secret|token|key|cred|auth|cookie|session|jwt|pepper|salt|psk|pin(?![a-z])")
# Ends of a key that name a secret, beside those ENVSEC counts (its rule
# says what a save moves into the app's Secret, and stays as it is). A pin
# counts where it is a person's, not a board's (LED_PIN).
LAST = re.compile(r"(?i)(?:passcode|pwd|secret_?key|signing_?key|encryption_?key|master_?key|account_?key|key_base"
                  r"|credentials|creds|pre_?shared_?key|authorization|cookie|session_?id)$|(?:^|_)(?:jwt|pw|psk)$|_auth$"
                  r"|(?:user|admin|sim|login|access|security|unlock|alarm|door|parental)_?pin$")
CAMEL = re.compile(r"[a-z](?:J(?:wt|WT)|P[wW])$")
# "auth" or "pin" alone counts only as a variable; a number after a name does not.
VARIABLES = frozenset(("AUTH", "PIN"))
NUMBER = re.compile(r"_?[0-9]{1,4}$")
# Values that are no password: words for a state; under a name ending in
# "auth", words for a way to sign in and a web address (whose own login is
# hidden as any address's); under one ending in "pin", a board's pin (22,
# GPIO17). Anything else under such a name is hidden: it may be a password.
STATE = re.compile(r"(?i)true|false|null|none|nil|undefined|yes|no|on|off|enabled|disabled|unset|empty|missing"
                   r"|invalid|expired|required|optional|[01]")
NOT_SO = re.compile(r"(?i)not (?:found|set|valid|given|provided|configured|available|required|allowed|present)(?![A-Za-z0-9_-])")
# A value homestead_alerts' rules hid before these are asked.
HID = re.compile(r"(?:<(?:hidden|address)>)+(?: …)?")
# What a pod waits for, after a name such as "auth:" (homestead_alerts.FATAL_WAITS).
WAITS = re.compile(r"ImagePullBackOff|ErrImagePull|CrashLoopBackOff|CreateContainer(?:Config)?Error|RunContainerError"
                   r"|InvalidImageName|OOMKilled")
# Kubernetes' words for a field it refused. They stay shown; the value some of
# them repeat (the first group) is what is hidden.
FIELD_ERROR = re.compile(r"(?:(?:Invalid|Unsupported|Duplicate) value|Not found)(: )"
                         r"|(?:Required value|Forbidden:|Too long:|Too many:|Internal error:)(?= |$)")
# After the host of an address, its port: http://app-secret:8080/health.
PORT = re.compile(r""":[0-9]{1,5}(?=[/?#\s"',;)\]]|[.:]?(?:\s|$))""")
WAY_IN = re.compile(r"(?i)basic|digest|bearer|plain|login|cram-md5|ntlm|oauth2?|oidc|ldap|saml|forward|local|external"
                    r"|anonymous|trust|md5|scram(?:-sha-256)?|auto|headers?|allow|deny|want|ok|failed|success")
WEB = re.compile(r"(?i)https?://[^\s,;]+")
BOARD_PIN = re.compile(r"(?i)(?:gpio|[ad])?_?[0-9]{1,2}")
# A variable's name: ENVSEC's rule reads all of it (JWT_SECRET_FILE).
VARIABLE = re.compile(r"[A-Z][A-Z0-9_]*")
WORKING_DIRS = frozenset(("PWD", "OLDPWD"))
PASSWORD = re.compile(r"(?i)(?:passw(?:or)?d|passphrase|passcode|pwd)$")
KEY_CHAR = re.compile(r"[A-Za-z0-9_.-]")
KEY_CHARS = re.compile(r"[A-Za-z0-9_.-]*")
# From a key to its value: a closing quote (escaped, too, in JSON inside a
# text) or bracket, then "=", ":", ":=" or "=>". Not "://" or "==".
SEPARATOR = re.compile(r"""(?:\\*["'])?\]?[ \t]*(?:=>|:=|:(?!//)|=(?!=))[ \t]*""")
BLANKS = re.compile(r"[ \t]+")
# From a "--flag" to its value, on a command line or in a list of arguments.
AFTER_FLAG = re.compile(r"""(?:[ \t]+|\\*["'](?:[ \t]*,[ \t]*|[ \t]+)(?=\\*["']))(?!\\*["']?-)""")
SPACED_QUOTE = re.compile(r"""[ \t]+(?=\\*["'])""")
OPENING = re.compile(r"""\\*["']""")
QUOTED = {'"': re.compile(r'(?:[^"\\]|\\.)*'), "'": re.compile(r"(?:[^'\\]|\\.)*")}
# Outside a string an escape is stepped over, and a string that is not closed
# runs to the end: each character is looked at once.
STRUCTURE = re.compile(r'\\.|"(?:[^"\\]|\\.)*(?:"|\\?$)|[{}\[\]]')
# A bare value ends at whitespace, or at a mark another "name=" or "name:"
# follows: a password may hold a comma, a "&" or a ";" itself.
VALUE_END = re.compile(r"""[ \t\f\v]|[,;&](?=[ \t]|$|\\*["']?[A-Za-z0-9_.-]{1,64}\\*["']?[=:])""")
# A variable as Kubernetes and Go write one, its name before its value or after.
NAME_VALUE = re.compile(r"""(?i)(?:name|key)\\*["']?[ \t]*[:=][ \t]*\\*["']?([A-Za-z0-9_.-]{1,128})\\*["']?"""
                        r"""[ \t,;]+\\*["']?value\\*["']?[ \t]*[:=][ \t]*""")
VALUE_NAME = re.compile(r'"value"[ \t]*:[ \t]*"((?:[^"\\]|\\.)*)"[ \t]*,[ \t]*"(?:name|key)"[ \t]*:[ \t]*'
                        r'"([A-Za-z0-9_.-]{1,128})"')
CURL_USER = re.compile(r"""(?:-u|--user)(?:\\*["'][ \t]*,[ \t]*|[ \t=]+(?![ \t=]))\\*["']?[^ \t:"']{1,128}:([^ \t"'\\]+)""")
SCHEME_WORDS = frozenset(("bearer", "basic", "token", "digest", "negotiate"))
BEARER = re.compile(r"(?i)\b(bearer|basic)[ \t]+([A-Za-z0-9._~+/=-]{8,})")
# Tokens known by their own look, wherever they stand (GitHub, GitLab, Slack,
# npm, Vault, Tailscale, "sk-" API keys, AWS key ids, JWTs).
KNOWN = re.compile(r"(?<![A-Za-z0-9_.-])(?:(?:gh[opusr]_|github_pat_|glpat-|xox[a-z]-|xapp-|hvs\.|tskey-)"
                   r"[A-Za-z0-9_.-]{16,}|npm_[A-Za-z0-9]{30,}|sk-(?:[a-z0-9]{1,12}-){0,3}[A-Za-z0-9_]{16,}[A-Za-z0-9_-]*"
                   r"|(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9])"
                   r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]*)?)")
COLOUR = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# What a line must hold, lowercased, for each kind of rule to have anything
# to do: a cheap look (str.find) before the rules run. It reads the line
# only, never what was searched for.
ADDRESS_MARKS = (":/", ":\\", "@", "\\u")
KEY_MARKS = ("pass", "pw", "secret", "token", "key", "cred", "auth", "cookie", "session", "jwt", "pepper", "salt",
             "psk", "pin=", "pin:", "pin ", "pin\"", "pin'", "pin\\", "pin]", "pin\t", "pin>",
             *(f"pin{n}" for n in range(10)), "pin_")
TOKEN_MARKS = ("bearer", "basic", "ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_", "glpat-", "xox", "xapp-",
               "npm_", "hvs.", "sk-", "tskey-", "akia", "asia", "eyj", "curl")
MAYBE = ADDRESS_MARKS + KEY_MARKS + TOKEN_MARKS
LOGIN_STARTS = "=(\"'<[,"
# After the "@" of what is no login: an image's digest, a package's version
# (three numbers: an address has four, or a name), a systemd unit.
NOT_A_HOST = re.compile(r"(?:(?:sha|md)\d{1,4}:[0-9a-f]{12,}|[\^~]?\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.+-]+)?"
                        r"|[A-Za-z0-9_.\\-]+\.(?:service|socket|timer|mount|slice|scope|target|path))[,;:.)\]}\"'>]*$")
# Before the ":" of what is no login: who a mail is from or to (no port
# follows its host), and a time.
MAIL_LABEL = re.compile(r"(?i)(?:from|to|cc|bcc|mailto|sender|recipient|reply-to|e-?mail|contact|author):[^:]+$")
TIME = re.compile(r"\d{1,2}:\d\d(?::\d\d(?:[.,]\d+)?)?$")
# The addresses most lines hold, by a stricter rule than Resources' (which
# decides every other one, and would answer the same): a known scheme, a
# login or none, a host and short, plain parts, ending its word. Lines
# holding only these (access logs, connection strings) skip the slower look.
_SHORT = (r"[a-z0-9.-]{1,80}(?::\d{1,5})?(?:/[a-z0-9._-]{1,15}(?![a-z0-9._-]))*/?"
          r"(?:\?(?:page|per_page|limit|offset)=\d{1,6})?(?=[ \t\"]|$)")
_SCHEMES = r"(?<![a-z0-9+.-])(?:https?|postgres(?:ql)?|mysql|mariadb|mongodb|rediss?|amqps?|mqtts?)://"
PLAIN_ADDRESS = re.compile("(?i)" + _SCHEMES + _SHORT)
PLAIN_LOGIN = re.compile("(?i)(" + _SCHEMES + r")[a-z0-9_.~!$*+-]{1,64}:[a-z0-9_.~!$*+-]{1,128}(?=@" + _SHORT + ")")
NOT_PLAIN = ("hook", "service", "push", "notify", "ntfy", "gotify", "apprise", "uptime", "kuma", "/bot", "\\")
# A JSON object or list after a line's time stamp (or alone), and a double
# quote at a word's edge.
JSON_AFTER = re.compile(r"((?:[^ \t{\[]+[ \t]+)?)[{\[]")
QUOTE_EDGE = re.compile(r'(?:(?<=[ \t])|^)"|"(?=[ \t]|$)')
PROGRAM = 200                      # characters of a program's path that are looked at
# A variable's field in the history of changes, and what it says there that
# is no value (homestead_changes).
ENV_FIELD = re.compile(r"(?:^|: )env (.+)$")
NOT_A_VALUE = re.compile(r"\(hidden(?:, changed)?\)|from (?:Secret|ConfigMap) \S+ \(\S+\)|from the pod's own fields")
# A private key as text, from its first line to its last.
KEY_BEGIN = re.compile(r"-----BEGIN (?:[A-Z0-9]{1,16} ){0,3}PRIVATE KEY(?: BLOCK)?-----")
KEY_END = re.compile(r"-----END (?:[A-Z0-9]{1,16} ){0,3}PRIVATE KEY(?: BLOCK)?-----")
KEY_HIDDEN = f"{HIDDEN} (private key)"
# Characters of one line the rules look at. A longer line with something to
# hide is shown to its last whole word before that, and says it is cut. An
# escaped character can stand in an address there, whose JSON is cut too.
LINE_MAX = 64 * 1024
CUT_HERE = f"{HIDDEN} (line cut here: too long to show whole)"
WORDS = re.compile(r"\w+")
ESCAPED = re.compile(r"\\u00([2-7][0-9a-fA-F])")
CUT_VALUE = re.compile(r'"value"[ \t]*:[ \t]*"(?:[^"\\]|\\.)*(?:"[ \t]*,?[ \t]*(?:"(?:name|key)"?[ \t]*:?[ \t]*'
                       r'(?:"[A-Za-z0-9_.-]*)?)?|\\?)$')
# Seconds one read of a log (GET /api/logs) may spend hiding: its newest
# lines come first, and a cut says so.
VIEW_SECONDS = 2
# The hidden lines of the logs read last, so a log followed (read again every
# two seconds) is not hidden from the start each time: at most KEEP_LOGS
# logs, KEEP_SECONDS each, KEEP_BYTES of memory in all (a line's own, and
# LINE_COSTS for its digest and place). A line is known by a keyed
# digest, never as written, and only viewed() reads it: a role that reads
# logs as written neither fills nor sees it.
KEEP_LOGS, KEEP_SECONDS, KEEP_BYTES, LINE_COSTS = 16, 30, 16 * 1024 * 1024, 160
_kept, _keep_lock, _digest_key = {}, threading.Lock(), secrets.token_bytes(32)


def save_role():
    import homestead_routes as ROUTER
    return ROUTER.role(SAVE[1], SAVE[0]) or "operator"


def reads_as_written(role):
    import homestead_auth as AUTH
    return AUTH.allows(role, save_role())


def system(ns):
    """Whether ns is a system namespace: on Homestead's list, or one
    homestead_namespaces counts as one by its name."""
    import homestead_namespaces as NAMESPACES
    import homestead_workloads as WORKLOADS
    return ns in (WORKLOADS.SYS_NS or ()) or NAMESPACES.is_system({"metadata": {"name": str(ns or "")}})


def refusal(ns):
    """The answer for a role below save_role() asking for a system namespace's log."""
    need = save_role()
    return {"error": f"Logs in {ns} need the {need} role: system parts print how the cluster was set up.",
            "role": need}


def left_out(app):
    return f"{app}: its logs need the {save_role()} role (a system namespace)"


def _key_start(line, at):
    """Where the key holding the keyword at line[at] starts (at most 64 back)."""
    first = at
    while first > 0 and at - first < 64 and KEY_CHAR.match(line, first - 1):
        first -= 1
    return first


def names_a_secret(name):
    """Whether a key's name says its value is a password or a token, for
    what a role is shown; what a save moves into a Secret is ENVSEC's to
    say. A name written as a variable (DB_PASSWORD_FILE) counts wherever
    ENVSEC counts it; any other by its last word, so a count of tokens stays
    readable. A number at its end is left out (SMTP_PASS1)."""
    flat = name[-128:].strip("-.").replace("-", "_").replace(".", "_")
    if flat in WORKING_DIRS:
        return False
    flat = NUMBER.sub("", flat)
    if LAST.search(flat) or CAMEL.search(flat) or flat in VARIABLES:
        return True
    if VARIABLE.fullmatch(flat):
        return ENVSEC.secretish(flat)
    return any(found.end() == len(flat) for found in ENVSEC.SECRETISH.finditer(flat))


def _ordinary(name, value, line="", at=0):
    """Whether a value is a word for a state, no password (STATE), also one
    of several words that starts at line[at] without quotes (NOT_SO)."""
    kind = NUMBER.sub("", name[-128:].strip("-.")).lower()
    return bool(STATE.fullmatch(value) or HID.fullmatch(value) or WAITS.fullmatch(value)
                or NOT_SO.fullmatch(value) or (line and NOT_SO.match(line, at))
                or (kind.endswith("auth") and (WAY_IN.fullmatch(value) or WEB.fullmatch(value)))
                or (kind.endswith("pin") and BOARD_PIN.fullmatch(value)))


def value_at(line, at):
    """(start, end) of the value from line[at] on, a quoted one without its
    quotes, a map or list whole. One that is not closed runs to the line's end."""
    quote = OPENING.match(line, at)
    if quote:
        mark, start = quote.group(0), quote.end()
        if len(mark) == 1:
            return start, QUOTED[mark].match(line, start).end()
        close = line.find(mark, start)       # \"value\" inside another text
        return start, len(line) if close < 0 else close
    if line[at:at + 1] in ("{", "["):
        depth = 0
        for found in STRUCTURE.finditer(line, at):
            depth += {"{": 1, "[": 1, "}": -1, "]": -1}.get(found.group(0), 0)
            if not depth:
                return at, found.end()
        return at, len(line)
    found = VALUE_END.search(line, at)
    end = found.start() if found else len(line)
    while end > at and line[end - 1] in "\"'})]":
        end -= 1
    return at, end


def _apart(line, start, end, name):
    """Where the value of the key line[start:end] starts, or None."""
    found = SEPARATOR.match(line, end)
    if not found and name.startswith("--"):
        found = AFTER_FLAG.match(line, end)
    if not found and PASSWORD.search(name):
        found = SPACED_QUOTE.match(line, end)
    return found.end() if found else None


def host(text, start, end):
    """Whether text[start:end] is the host of an address that gives its port:
    an app's name there is no name of a password, and the port no value."""
    return text.endswith("://", 0, start) and PORT.match(text, end) is not None


def _keys(line):
    """The values that stand after a key naming a secret. Names are looked for
    again from the start of a value: it can be a name itself, with its own
    value behind it ("web-auth: --db-password x", for an app of that name)."""
    out, done, covered, again = [], 0, 0, 0
    while found := HINT.search(line, done):
        # The key's end first, and once for each key: linear in the line.
        end = KEY_CHARS.match(line, found.end()).end()
        start, done = max(done, _key_start(line, found.start())), end
        name = line[start:end]
        if not names_a_secret(name) or host(line, start, end):
            continue
        if line[end:end + 1] == ">" and line[start - 1:start] in ("<", ":"):      # <password>x</password>
            close = line.find("<", end)
            first, end = end + 1, len(line) if close < 0 else close
            if end > first and not _ordinary(name, line[first:end]):
                out.append((first, end))
                covered = max(covered, end)
            done = end
            continue
        begin = _apart(line, start, end, name)
        if begin is None:
            continue
        refused = FIELD_ERROR.match(line, begin)
        if refused:
            done = refused.end()
            if not refused.group(1):
                continue
            begin = refused.end()
        first, end = value_at(line, begin)
        word, scheme = name.lower(), line[first:end].split(" ", 1)[0].lower()
        if word.endswith("cookie") and first == begin:
            end = len(line)                  # Cookie: a=x; b=y
        elif scheme in SCHEME_WORDS and BLANKS.match(line, first + len(scheme)):
            value = BLANKS.match(line, first + len(scheme)).end()
            if scheme in ("digest", "negotiate"):
                first, end = value, len(line)
            elif value < end:                # quoted, scheme and all
                first = value
            else:
                first, end = value_at(line, value)
        elif word.endswith("authorization") and first == begin:
            end = len(line)                  # a scheme of several parts
        if end > first and line[first:end] != HIDDEN and \
                not _ordinary(name, line[first:end], line if first == begin else "", first):
            again += end - first if first < covered else 0
            if again > LINE_MAX:
                end = len(line)              # names within names: a bound on the work, and none of it shown
            out.append((first, end))
            covered = max(covered, end)
            if covered == len(line):
                break
            done = first
        else:
            done = max(end, begin)
    return out


def _variables(line):
    """The values of variables written as a name and a value apart."""
    out, done = [], 0
    for found in NAME_VALUE.finditer(line):
        # One inside a value already taken is hidden with it.
        if found.start() >= done and names_a_secret(found.group(1)):
            start, done = value_at(line, found.end())
            out.append((start, done, found.group(1)))
    out += [(*found.span(1), found.group(2)) for found in VALUE_NAME.finditer(line) if names_a_secret(found.group(2))]
    return [(start, end) for start, end, name in out if not _ordinary(name, line[start:end])]


def _tokens(line):
    """Tokens known without a key: after Bearer or Basic (a word that does
    not look like prose), and the forms of KNOWN."""
    out = [found.span() for found in KNOWN.finditer(line)]
    for found in BEARER.finditer(line):
        word = found.group(2)
        if found.group(1).lower() == "basic" and len(word) % 4:
            continue                         # base64 comes in fours
        if len(word) >= 20 or any(c.isdigit() or c == "=" for c in word):
            out.append(found.span(2))
    return out


def spans(line):
    """What every rule but the one for addresses hides of a line."""
    low = line.lower()
    keys = _has(low, KEY_MARKS)
    out = _keys(line) if keys else []
    if keys and "value" in low:
        out += _variables(line)
    if _has(low, TOKEN_MARKS):
        out += _tokens(line)
        if "curl" in low:
            out += [found.span(1) for found in CURL_USER.finditer(line)]
    return out


def _replace(line, spans):
    out, done = [], 0
    for start, end in sorted(spans):
        if end <= done:
            continue
        if start > done or not out:          # values that touch or overlap are one
            out += [line[done:start], HIDDEN]
        done = end
    return "".join(out) + line[done:]


def _login_word(word):
    """word without a login that has no scheme before its "@": "a:b@host"."""
    at = word.rfind("@")
    if at <= 0 or at + 1 >= len(word) or not (word[at + 1].isalnum() or word[at + 1] == "["):
        return word
    # Its name starts after the last mark before its ":" (a password may hold marks).
    colon = max(word.find(":", 1), 0)
    start = max(word.rfind(mark, 0, colon) for mark in LOGIN_STARTS) + 1
    login = word[start:at]
    if ":" not in login[1:] or "/" in login or "\\" in login or login.startswith(HIDDEN):
        return word
    if NOT_A_HOST.match(word, at + 1) or TIME.match(login) or MAIL_LABEL.match(word, start):
        return word
    return word[:start] + HIDDEN + word[at:]


def _json(text):
    try:
        json.loads(text)
    except (ValueError, RecursionError):
        return False
    return True


def _addresses(text, low):
    """text with its addresses masked as Resources masks them, the common
    ones first (PLAIN_ADDRESS)."""
    if not _has(low, NOT_PLAIN) and low[:1] not in "{[":
        shown = PLAIN_LOGIN.sub(r"\1" + HIDDEN, text) if "@" in text else text
        if shown.count("@") == shown.count(HIDDEN + "@") and \
                shown.count(":/") == len(PLAIN_ADDRESS.findall(shown.replace(HIDDEN + "@", ""))):
            return shown
    return _every_address(text)


def _every_address(text):
    """text with its addresses masked as Resources masks them. A log line is
    not one value: a JSON object after its time stamp is masked as JSON, and
    elsewhere a double quote at a word's edge ends an address (a quoted
    address in an access log), so the address before it stays readable."""
    head = JSON_AFTER.match(text)
    if head and _json(text[head.end(1):]):
        return head.group(1) + MASKS.strip_url_secrets(text[head.end(1):])
    if '"' not in text:
        return MASKS.strip_url_secrets(text)
    return '"'.join(MASKS.strip_url_secrets(part) for part in QUOTE_EDGE.split(text))


def _has(low, marks):
    return any(mark in low for mark in marks)


def _maybe(text):
    return _has(text.lower(), MAYBE)


def _hide(body, low):
    """body with every rule run that its lowercased text, low, may need."""
    if "-----begin" in low:
        body = blocks(body)
    if _has(low, ADDRESS_MARKS):
        body = _addresses(body, low)
    found = spans(body)
    if found:
        body = _replace(body, found)
    if body.count("@") > body.count(HIDDEN + "@"):
        body = MASKS.WORD.sub(lambda found: _login_word(found.group(0)) if "@" in found.group(0) else found.group(0), body)
    return body


def line(text):
    """One line with the known password and token forms hidden (the
    module's notes); its line end is kept. A line with something to hide
    loses its colour codes, which can stand between a key and its value."""
    low = text.lower()
    if not _has(low, MAYBE):
        return text
    body = text.rstrip("\r\n")
    if len(body) > LINE_MAX:
        return _cut(body) + text[len(body):]
    plain = COLOUR.sub("", body) if "\x1b" in body else body
    shown = _hide(plain, low if plain is body else plain.lower())
    return text if shown == plain else shown + text[len(body):]


def _cut(body):
    """The start of a line over LINE_MAX, hidden, and that it is cut there:
    to its last whole word, without a value whose name is not in it."""
    body = COLOUR.sub("", body[:LINE_MAX])
    body = body[:max(body.rfind(" "), body.rfind("\t")) + 1]
    value = body.rfind('"value"')
    if value >= 0 and CUT_VALUE.match(body, value):
        body = body[:value]
    body = ESCAPED.sub(lambda found: _unescaped(found.group(0), found.group(1)), body)
    return _hide(body, body.lower()) + CUT_HERE


def _unescaped(written, code):
    said = chr(int(code, 16))
    return written if said in "\"\\\x7f" else said


def text(log):
    """A whole log, each line as line() leaves it; line ends kept."""
    if not isinstance(log, str) or not _maybe(log):
        return log
    return "".join(line(piece) for piece in log.splitlines(keepends=True))


def message(said, length):
    """What Kubernetes says of an object, hidden by the same rule and then
    cut to length: for the lists that are read once for every role."""
    return str(text(str(said or "")))[:length]


def outside(said, length=None):
    """What something other than Homestead said of a job, a disk or a backup,
    as everyone reads it, whatever their role, and as it is kept and sent:
    by the same rule, and then cut to length, never inside an address."""
    shown = named("", str(said or ""))
    return shown if length is None else MASKS.cut(shown, length)


def everywhere(said):
    """A copy of an answer with every text in it by the rule of outside()."""
    if isinstance(said, dict):
        return {name: everywhere(value) for name, value in said.items()}
    if isinstance(said, (list, tuple)):
        return [everywhere(value) for value in said]
    return outside(said) if isinstance(said, str) else said


def cut(said, length):
    """A message shortened to length characters as MASKS.cut() does it, and
    never inside a password or token: one that would be cut is left out
    with its word. So who reads it hidden after the cut reads no more than
    if it was hidden first, and a list kept for every role can be cut."""
    said = str(said or "")
    if len(said) > length:
        said = COLOUR.sub("", said)          # line() drops them where it hides
    kept = MASKS.cut(said, length)
    if len(said) <= length:
        return kept
    head = JSON_AFTER.match(said)
    if head and _json(said[head.end(1):]):
        return _cut_json(said, length)
    whole, body, mark = named("", said), kept.removesuffix("…"), kept[len(kept.removesuffix("…")):]
    while body.strip() and not whole.startswith(named("", body)):
        body = body.rstrip()
        body = body[:len(body) - len(body.split()[-1])]
        mark = "…"
    return body + mark if body.strip() else whole[:length]


def _cut_json(said, length):
    """cut() for a JSON object, which is not one once cut and is hidden as
    any line then: the longest start of it in which no word shows that is
    hidden in the whole of it."""
    whole, body = named("", said), said[:length]
    whole += json.dumps(whole)               # its words as said may write them: \u00e9
    for word in reversed([found.span() for found in WORDS.finditer(said) if found.start() < length]):
        if said[slice(*word)] in whole and all(shown in whole for shown in WORDS.findall(named("", body))):
            break
        body = said[:word[0]]
    return body if len(body) == length else body + "…"


def viewed(log, name):
    """text() for the Logs view: a log named name, hidden newest line first
    for VIEW_SECONDS at most. A cut shows the newest lines and says so."""
    with _keep_lock:
        _drop_old()
    if not _maybe(log):
        return log
    pieces, until = log.splitlines(keepends=True), time.monotonic() + VIEW_SECONDS
    with _keep_lock:
        known = (_kept.get(name) or (0, {}, 0))[1]
    out, lines = [], {}
    for piece in reversed(pieces):
        if time.monotonic() > until and out:
            out.append(f"(Log cut: hiding passwords took more than {VIEW_SECONDS} seconds, "
                       f"so Homestead is showing the newest {len(out)} lines.)\n")
            break
        if not _maybe(piece):
            out.append(piece)
            continue
        digest = hashlib.blake2b(piece.encode("utf-8", "surrogatepass"), key=_digest_key, digest_size=16).digest()
        shown = known.get(digest)
        lines[digest] = shown = line(piece) if shown is None else shown
        out.append(shown)
    _keep(name, lines)
    return "".join(reversed(out))


def _keep(name, lines):
    size = sum(map(sys.getsizeof, lines.values())) + LINE_COSTS * len(lines)
    with _keep_lock:
        _kept.pop(name, None)
        _kept[name] = (time.monotonic(), lines, size)       # the last read is the last in it
        _drop_old()


def _drop_old():
    now, size, count = time.monotonic(), 0, 0
    for key in reversed(list(_kept)):
        at, _lines, own = _kept[key]
        size, count = size + own, count + 1
        if now - at > KEEP_SECONDS or size > KEEP_BYTES or count > KEEP_LOGS:
            del _kept[key]


def in_place(node):
    """Every text in a map or list as line() leaves it, in place; returns node."""
    pairs = list(node.items()) if isinstance(node, dict) else list(enumerate(node)) if isinstance(node, list) else []
    for key, item in pairs:
        if isinstance(item, str):
            node[key] = text(item)
        else:
            in_place(item)
    return node


def for_role(role, answer):
    """answer (a text, or a map or list of them) as role reads it: as written
    for save_role() and above; for a role below, a copy with every text
    masked (the original may be shared)."""
    if reads_as_written(role):
        return answer
    return text(answer) if isinstance(answer, str) else in_place(copy.deepcopy(answer))


def blocks(said):
    """said with the inside of every private key in it hidden, its first and
    last line kept; one that is not closed is hidden to the end."""
    out, done = [], 0
    while found := KEY_BEGIN.search(said, done):
        close = KEY_END.search(said, found.end())
        out.append(said[done:found.end()])
        done = close.start() if close else len(said)
        inside = said[found.end():done]
        key = inside.strip()
        if key:
            start = inside.find(key[0])      # the blanks around it stay
            out += [inside[:start], KEY_HIDDEN, inside[len(inside.rstrip()):]]
        else:
            out.append(inside)
    return "".join(out) + said[done:]


def named(name, value):
    """A variable's value, or a seed file's text, as such a role reads it:
    nothing of it when its name says it is a password or a token."""
    if not isinstance(value, str) or not value:
        return value
    if names_a_secret(name) and not _ordinary(name, value):
        return ENVSEC.MASK
    return text(blocks(MASKS.strip_url_secrets(value)))


def variable(name, value):
    """named() for a variable, whose name also counts as saving the form counts it."""
    secret = value and ENVSEC.secretish(name) and not _ordinary(str(name), str(value))
    return ENVSEC.MASK if secret else named(str(name), value)


def header(name, value):
    """variable() for an HTTP header, whose name also counts as it does in
    a log line (Authorization: x, Cookie: x)."""
    shown = variable(name, value)
    return shown if named("", f"{name}: {value}") == f"{name}: {shown}" else ENVSEC.MASK


def _by_argument(given):
    """A command and its arguments, the value of each that is named as a
    password hidden. Each is known whole here, so one with spaces in it is
    hidden whole."""
    out, follows = [], False
    for said in map(str, given):
        key, equals, value = said.partition("=")
        if follows and said and not said.startswith("-"):
            said = HIDDEN
        elif equals and value and KEY_CHARS.fullmatch(key) and names_a_secret(key) and not _ordinary(key, value):
            said = f"{key}={HIDDEN}"
        follows = said.startswith("--") and bool(KEY_CHARS.fullmatch(said)) and names_a_secret(said)
        out.append(said)
    return out


def arguments(given):
    """A command and its arguments on one line, as such a role reads them."""
    return named("", " ".join(_by_argument(given)))


def argument_list(given):
    """arguments() that stay a list. One that is hidden only for what stands
    before it, or for the program (curl -u user:pass), is hidden whole."""
    known = _by_argument(given)
    out = [named("", said) for said in known]
    program = given[0] if given and len(given[0]) <= PROGRAM else ""
    return out[:1] + [said if named("", f"{program} {before} {own}").endswith(f" {said}") else HIDDEN
                      for before, own, said in zip(known, known[1:], out[1:])]


def form(payload, deployment):
    """The Edit form (workload_edit_payload) as such a role reads it, in
    place; returns it. Every text in it is masked; a variable and a seed
    file by its name too, and an init container's command by argument."""
    ENVSEC.read_only(payload)
    containers, seeds = payload.get("containers") or [], payload.get("seed_configs") or []
    # Each value is masked once, as a save compares it (a second look at
    # masked text can take more of it): these apart from the rest.
    shown = [{key: variable(key, value) for key, value in (container.pop("env", None) or {}).items()}
             for container in containers]
    payload.update(env={}, seed_configs=[])
    in_place(payload)
    for container, env in zip(containers, shown):
        container["env"] = env
    payload["env"] = shown[0] if shown else {}
    pod = deployment["spec"]["template"]["spec"]
    commands = {init.get("name", ""): (init.get("command") or []) + (init.get("args") or [])
                for init in pod.get("initContainers") or []}
    payload["seed_configs"] = [{**seed, "value": named(seed["key"], seed["value"]),
                                "command": arguments(commands.get(seed["init_container"], []))} for seed in seeds]
    return payload


def changes(role, answer):
    """The history of changes (its entries, each with its changes) as role
    reads it: for_role(), and a variable by its name too."""
    if reads_as_written(role):
        return answer
    answer = copy.deepcopy(answer)
    for entry in answer.get("entries") or []:
        for row in entry.get("changes") or []:
            found = ENV_FIELD.search(str(row.get("field") or ""))
            for side, hidden in (("before", "(hidden)"), ("after", "(hidden, changed)")):
                said = row.get(side)
                if not isinstance(said, str) or not said:
                    continue
                if found and not NOT_A_VALUE.fullmatch(said) and variable(found.group(1), said) == ENVSEC.MASK:
                    row[side] = hidden
                else:
                    row[side] = blocks(said)
    return in_place(answer)


def viewable(workloads, role, apps=()):
    """(workloads role may read the logs of, what was asked for and left out)."""
    if reads_as_written(role):
        return workloads, []
    keep = [w for w in workloads or [] if not system(w.get("ns"))]
    chosen = {a for a in apps or [] if "/" in a}
    gone = sorted(f"{w.get('ns')}/{w.get('name')}" for w in workloads or []
                  if system(w.get("ns")) and f"{w.get('ns')}/{w.get('name')}" in chosen)
    return keep, gone
