"""What every answer says about how a browser may use it, in one place.

server.py sends these with each answer it gives, and homestead_fleet with each
answer of a linked Homestead it passes on. No imports from the rest of
Homestead, so a helper that runs on its own can take this file too.
"""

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


def security(tls):
    """The headers, as (name, value) in the order they are sent. tls: whether the
    request came in encrypted, which server.py decides (_over_tls)."""
    sent = [("Content-Security-Policy", POLICY),
            ("X-Frame-Options", "DENY"),
            ("X-Content-Type-Options", "nosniff"),
            ("Referrer-Policy", "same-origin"),
            ("Permissions-Policy", "camera=(), microphone=(), geolocation=()")]
    if tls:
        sent.append(("Strict-Transport-Security", "max-age=31536000"))
    return sent


# What a relayed answer never keeps of the other Homestead's own: the names
# above, and the trial form of the policy.
REPLACED = frozenset(name.lower() for name, _ in security(True)) | {"content-security-policy-report-only"}
