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
"""
import homestead_cfaccess as CFACCESS


class Address(str):
    """The address shown for a request. peer is the one its connection came
    from, and source what limits count it by; both are the address itself, but
    for a request Cloudflare Access signed."""

    def __new__(cls, shown, peer=None, access=None):
        made = super().__new__(cls, shown)
        made.peer = str(shown if peer is None else peer)
        made.access = access
        return made

    @property
    def reported(self):
        """Whether the address shown is Cloudflare's word, not the connection's."""
        return str(self) != self.peer

    @property
    def source(self):
        return identity(self.access) or self.peer


def identity(access):
    """Who a checked Access token is for, named so that it is never taken for an
    address: a person by email, a service token (which has none) by its client id,
    anyone else by Cloudflare's id for them. "" when it names nobody."""
    for claim in ("email", "common_name", "sub"):
        value = (access or {}).get(claim)
        if isinstance(value, str) and value.strip():
            return f"access-{claim}:{value.strip().lower()}"
    return ""


def address(connected, reported, access):
    """The Address of a request: the socket's own (host, port), what Cloudflare's
    header says, and the claims of the Access token the guard checked."""
    peer, reported = (connected or ("",))[0], (reported or "").strip()
    # Without Access set up, that header is anyone's to send.
    return Address(reported if reported and CFACCESS.enabled() else peer, peer, access)
