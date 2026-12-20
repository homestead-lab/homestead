"""The cookies a request carries, as Homestead reads them."""


def read(header):
    """name: value for each cookie in a Cookie header."""
    out = {}
    for part in (header or "").split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            out[k] = v
    return out
