"""What every answer says about how a browser may use it, in one place.

server.py sends these with each answer it gives, and homestead_fleet with each
answer of a linked Homestead it passes on. The page shown while Homestead's data
moves has a policy of its own (own_page). No imports from the rest of Homestead:
the helper that serves that page takes this file too.
"""
import base64
import hashlib
import re

# Inline handlers are how the pages are written, so scripts may be inline - but
# only from here: no script, frame or form from elsewhere, and no framing of
# Homestead at all. A hash or nonce in script-src would make browsers ignore
# 'unsafe-inline', and every inline handler would stop, so none is listed here
# while tests/test_inline_handlers.py still counts any.
POLICY = "; ".join([
    "default-src 'self'",
    "script-src 'self' 'unsafe-inline'",
    "style-src 'self' 'unsafe-inline'",
    "font-src 'self' data:",
    "img-src 'self' data: blob: https:",
    "connect-src 'self'",
    "worker-src 'self' blob:",
    "frame-ancestors 'none'",
    "form-action 'self'",
    "base-uri 'self'",
    "object-src 'none'",
])


def inline_hashes(page, tag):
    """What a policy lists to allow each script or style written in the page itself,
    worked out from its text; one that names a file (src) has none."""
    found = re.findall(rf"<{tag}(\s[^>]*)?>(.*?)</{tag}\s*>", page, re.S | re.I)
    return ["'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"
            for attributes, text in found if not re.search(r"\ssrc\s*=", attributes, re.I)]


def own_page(page=""):
    """The policy of a page that needs nothing but itself: its own scripts and styles,
    by hash, and requests to the address it came from. Without a page, nothing at all."""
    allowed = [(f"{tag}-src", inline_hashes(page, tag)) for tag in ("script", "style")]
    return "; ".join(["default-src 'none'"] + [f"{name} {' '.join(hashes)}" for name, hashes in allowed if hashes]
                     + (["connect-src 'self'"] if page else [])
                     + ["frame-ancestors 'none'", "form-action 'none'", "base-uri 'none'"])


def security(tls, policy=POLICY, referrer="same-origin"):
    """The headers, as (name, value) in the order they are sent. tls: whether the
    request came in encrypted, which server.py decides (_over_tls)."""
    sent = [("Content-Security-Policy", policy),
            ("X-Frame-Options", "DENY"),
            ("X-Content-Type-Options", "nosniff"),
            ("Referrer-Policy", referrer),
            ("Permissions-Policy", "camera=(), microphone=(), geolocation=()")]
    if tls:
        sent.append(("Strict-Transport-Security", "max-age=31536000"))
    return sent


# What a relayed answer never keeps of the other Homestead's own: the names
# above, and the trial form of the policy.
REPLACED = frozenset(name.lower() for name, _ in security(True)) | {"content-security-policy-report-only"}
