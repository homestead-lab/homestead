"""Where a request came from: what is shown of it, and what limits count it by.

The two differ behind Cloudflare Access. The client address in Cloudflare's own
header is what Cloudflare reports: worth showing in the sign-in history, as
reported. A limit counts by what was checked instead: the person (or the
service token) in the signed Access token. Nothing has to be set up for that,
and it holds however the request reached Homestead - a Kubernetes Service can
hide the address of the proxy in front, so a list of trusted proxy addresses
would not. Every other request is counted by the address its connection came
from. server.py reads the headers; a forwarding header any client can write is
never used.

The hostname a request names matters too. Any name that leads here is answered,
since a person may have given Homestead one in DNS without telling it. But
attempts under a name Homestead does not recognise count apart, so they use up
nobody's attempts at an address it does: an IP address, the Service's names in
the cluster, and the addresses saved in Homestead. ALLOWED_HOSTNAMES goes
further, and names the only ones answered.
"""
import ipaddress
import re

import homestead_cfaccess as CFACCESS
import homestead_names as NAMES

HEALTH = ("/healthz", "/readyz")        # answered under any name: the kubelet and uptime checks ask
REFUSED = ("Homestead does not answer to this hostname. Use one that ALLOWED_HOSTNAMES lists, "
           "or Homestead's IP address.")
_NAME = re.compile(r"(?=.{1,253}$)[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?(\.[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?)*")
_allowed = frozenset()
_namespace = ""
_saved = None


def hostname(host):
    """A Host header, or an address a person wrote, as the name alone: lower
    case, without a scheme, a port, a path or the final dot."""
    text = str(host or "").strip().lower()
    text = text.split("://", 1)[-1].split("/", 1)[0]
    if text.startswith("["):
        return text[1:].split("]", 1)[0]
    if text.count(":") == 1:
        text = text.split(":", 1)[0]
    return text.removesuffix(".")


def bind(text, namespace, saved):
    """text is ALLOWED_HOSTNAMES: names separated by commas or spaces, empty to
    answer every name. One that cannot be read stops Homestead, as a number
    setting does (homestead_env): starting without it would answer to more names
    than the person meant. saved answers the addresses saved in Homestead."""
    global _allowed, _namespace, _saved
    names = set()
    for entry in re.split(r"[,\s]+", text or ""):
        name = hostname(entry)
        if entry and not _is_address(name):
            if not _NAME.fullmatch(name):
                shown = re.sub(r"[\x00-\x1f\x7f]", "?", entry[:40])
                raise SystemExit(f'Homestead did not start: ALLOWED_HOSTNAMES has "{shown}". '
                                 "It must be hostnames, separated by commas, such as homestead.example.com.")
            names.add(name)
    _allowed, _namespace, _saved = frozenset(names), namespace, saved


def _is_address(name):
    try:
        return bool(ipaddress.ip_address(name.split("%", 1)[0]))
    except ValueError:
        return False


def _always(name):
    """An IP address, this machine, the Service's names in the cluster, or no
    name at all (a client older than the Host header): no DNS anyone else runs
    can lead a browser here under one of these."""
    inside = [f"{NAMES.BRAND}{tail}" for tail in (
        "", f".{_namespace}", f".{_namespace}.svc", f".{_namespace}.svc.cluster.local")]
    return not name or _is_address(name) or name == "localhost" or name in inside


def recognised(host):
    """Whether Homestead knows the hostname a request named as its own."""
    name = hostname(host)
    if _always(name) or name in _allowed:
        return True
    try:
        return name in {hostname(url) for url in (_saved() if _saved else ()) if url}
    except Exception:       # the saved addresses cannot be read now: counted apart, never refused
        return False


def refused(host, path):
    """Whether ALLOWED_HOSTNAMES keeps this request out."""
    name = hostname(host)
    return bool(_allowed) and path not in HEALTH and name not in _allowed and not _always(name)


class Address(str):
    """The address shown for a request. peer is the one its connection came
    from, and source what limits count it by; both are the address itself, but
    for a request Cloudflare Access signed or one under an unknown hostname."""

    def __new__(cls, shown, peer=None, access=None, host=""):
        made = super().__new__(cls, shown)
        made.peer = str(shown if peer is None else peer)
        made.access = access
        made.host = host
        return made

    @property
    def reported(self):
        """Whether the address shown is Cloudflare's word, not the connection's."""
        return str(self) != self.peer

    @property
    def elsewhere(self):
        """Whether it named a hostname Homestead does not recognise, and no
        person Access vouches for. Attempts under one count apart."""
        return not identity(self.access) and not recognised(self.host)

    @property
    def source(self):
        return identity(self.access) or (f"elsewhere:{self.peer}" if self.elsewhere else self.peer)


def identity(access):
    """Who a checked Access token is for, named so that it is never taken for an
    address: a person by email, a service token (which has none) by its client id,
    anyone else by Cloudflare's id for them. "" when it names nobody."""
    for claim in ("email", "common_name", "sub"):
        value = (access or {}).get(claim)
        if isinstance(value, str) and value.strip():
            return f"access-{claim}:{value.strip().lower()}"
    return ""


def address(connected, reported, access, host):
    """The Address of a request: the socket's own (host, port), what Cloudflare's
    header says, the claims of the Access token the guard checked, and the Host
    header."""
    peer, reported = (connected or ("",))[0], (reported or "").strip()
    # Without Access set up, that header is anyone's to send.
    return Address(reported if reported and CFACCESS.enabled() else peer, peer, access, host)
