"""How the SMB server gets its users' passwords: from a Secret, when it starts.

The server's arguments name an environment variable, $(HOMESTEAD_SMB_LOGIN_1),
and Kubernetes fills it from the homestead-share-logins Secret. Homestead writes
that Secret from the saved share passwords (homestead-share-credentials):

  login.<revision>.<user>   a password as the server is started with it
  kept.<user>               see "The change-over" below

The revision is random, and new with each new password. So a new password
changes the pod, which restarts the server with it, and a login that is written
never changes under a server that may start again. Logins are only added here.
One is removed when the running server has not named it for DROP_AFTER seconds
(unused()): another copy of Homestead may be about to start the server with it,
or to put back a server that has it.

The Secret is apart from the saved passwords, so a config backup neither holds
nor replaces what the running server needs to start. Logins are written again
from the saved passwords when they do not match.

The change-over: earlier releases put the saved text in the arguments, where the
characters $ " ` and \\ need escapes. A server set up that way by hand has the
escaped text saved, while its users sign in without the escapes. When this
Secret is first made, such a text is noted as kept.<user> and goes on meaning
the same login. Any other text means what it says, as does every password set
later. The note is also saved beside the password ("kept" in the saved
entries), so the decision outlives this Secret and a config backup holds it;
the note here stays for an older release, which drops what it does not know.
So this is decided once.
"""
import base64
import re
import secrets

ENV = "HOMESTEAD_SMB_LOGIN_"
LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"
DROP_AFTER = 600
_UNUSED_SINCE = {}

# A text whose every special character is escaped, so there is one login it can
# mean. "$(" is left out: Kubernetes may read it as a variable of its own.
_ESCAPED = re.compile(r'(?:[^\\$"`*?\[\t;]|\\["`]|\\\$(?!\()|\\\\\\\\)+')
# What may follow a password in a login set up by hand: ;ID;group;GID.
_FIELDS = re.compile(r"([^;]*)((?:;[A-Za-z0-9_.-]*)*)", re.S)


def escaped(text):
    """Whether a saved text can only be the escaped form of another one."""
    password, fields = _split(text)
    return bool("\\" in password and "  " not in password and _ESCAPED.fullmatch(password))


def _split(text):
    """(password, the fields after it). A password saved in Homestead never
    holds a ";", so one is there only in a login set up by hand."""
    found = _FIELDS.fullmatch(text)
    return found.groups() if found else (text, "")


def login(text, kept=False):
    """A saved text as the server is started with it. The server turns \\0ooo
    back into the byte with that octal number, so everything but plain letters
    and digits is written so and arrives exactly as it was typed."""
    password, fields = _split(text)
    if kept:
        password = re.sub(r'\\([$"`])', r"\1", password.replace("\\\\\\\\", "\0")).replace("\0", "\\")
    return re.sub(rb"[^A-Za-z0-9_.-]", lambda m: b"\\0%03o" % m[0][0], password.encode()).decode() + fields


def _value(text):
    return base64.b64encode(text.encode()).decode()


def _container(deployment):
    spec = (((deployment or {}).get("spec") or {}).get("template") or {}).get("spec") or {}
    return next((row for row in spec.get("containers") or [] if "-u" in (row.get("args") or [])), {})


def in_arguments(args):
    """The users and texts written whole in a server's arguments, as earlier
    releases wrote them; a login that names its variable is not one."""
    users = {}
    for flag, value in zip(args, args[1:]):
        user, separator, text = str(value).partition(";")
        if flag == "-u" and separator and not text.startswith(f"$({ENV}"):
            users[user] = text
    return users


def named(deployment):
    """The Secret key each user of this Deployment signs in with."""
    container, keys = _container(deployment), {}
    refs = {f"$({item.get('name')})": ((item.get("valueFrom") or {}).get("secretKeyRef") or {}).get("key", "")
            for item in container.get("env") or [] if str(item.get("name")).startswith(ENV)}
    args = container.get("args") or []
    for flag, value in zip(args, args[1:]):
        user, _, text = str(value).partition(";")
        if flag == "-u" and refs.get(text):
            keys[user] = refs[text]
    return keys


def keys(deployment, users, typed, secret, saved_kept=()):
    """({user: key}, what to add to the Secret). A user keeps the key the
    Deployment names while it holds the right login; another one gets a new
    key, since one nothing names may be about to be removed. saved_kept are the
    users whose text the saved passwords say is kept."""
    data = (secret or {}).get("data") or {}
    whole = in_arguments(_container(deployment).get("args") or []) if secret is None else {}
    current, found, new = named(deployment), {}, {}
    for user, text in users.items():
        kept = False
        if user not in typed and escaped(text):
            kept = (user in saved_kept or data.get(f"kept.{user}") == _value(text)
                    or whole.get(user) == text)
            if kept and f"kept.{user}" not in data:
                new[f"kept.{user}"] = _value(text)
        value = _value(login(text, kept))
        if current.get(user) and data.get(current[user]) == value:
            found[user] = current[user]
        else:
            found[user] = f"login.{secrets.token_hex(8)}.{user}"
            new[found[user]] = value
    return found, new


def noted(texts, typed, secret):
    """The users whose text this Secret notes as kept, and still is."""
    data = (secret or {}).get("data") or {}
    return {user for user, text in texts.items()
            if user not in typed and escaped(text) and data.get(f"kept.{user}") == _value(text)}


def server(users, logins, secret_name):
    """(args, env) that sign in these users."""
    args, env = [], []
    for index, user in enumerate(sorted(users), 1):
        args += ["-u", f"{user};$({ENV}{index})"]
        env.append({"name": f"{ENV}{index}", "valueFrom": {"secretKeyRef": {
            "name": secret_name, "key": logins.get(user, "")}}})
    return args, env


def point(container, logins):
    """Name these keys in a container server() wrote the arguments for."""
    wanted = {f"$({item['name']})": item["valueFrom"]["secretKeyRef"]
              for item in container["env"] if item["name"].startswith(ENV)}
    for value in container["args"]:
        user, _, text = value.partition(";")
        if text in wanted:
            wanted[text]["key"] = logins[user]


def unused(deployment, texts, typed, secret, serving, now):
    """The keys that can go: logins not named by a server that has been serving
    at every check for DROP_AFTER seconds, and notes of a text that is no longer
    the saved one (texts, by user) or was typed in again since. Counted by the copy that checks, with
    its own clock only."""
    used = set(named(deployment).values())
    spare = {name for name, value in ((secret or {}).get("data") or {}).items()
             if (name.startswith("login.") and name not in used)
             or (name.startswith("kept.") and (name[5:] in typed or _value(texts.get(name[5:], "")) != value))}
    for name in list(_UNUSED_SINCE):
        if not serving or name not in spare:
            del _UNUSED_SINCE[name]
    if not serving:
        return []
    return sorted(name for name in spare if now - _UNUSED_SINCE.setdefault(name, now) >= DROP_AFTER)
