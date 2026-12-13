"""The service-account token Homestead sends to the API server (#1734).

It was read once, when the server started. The kubelet writes a new one to
the file about every hour; the old one is accepted only as long as the
cluster's extended expiry allows (a year on k3s and RKE2 defaults, much less
where it is turned off), and then every Kubernetes call failed until the pod
restarted. Token reads the file again at most every minute, and at once
after the API server refuses it (a 401).

A Token stands where the token's text did: it formats as the text (f"Bearer
{token}"), and is false when there is none (the local demo), so the modules
handed it at start-up (the API client, exec, the console, the file manager)
send the current one without keeping a copy."""
import threading
import time

EVERY = 60
_clock = time.monotonic     # a seam for the tests


class Token:
    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self._text, self._read = "", None
        self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as handle:
                text = handle.read().strip()
        except OSError:
            text = ""
        self._read = _clock()
        if text:
            self._text = text     # a file briefly empty or away keeps the last token

    def text(self):
        with self._lock:
            if self._read is None or _clock() - self._read >= EVERY:
                self._load()
            return self._text

    def refused(self, sent):
        """The API server refused sent (a 401): read the file now. True when
        the token is no longer sent - another request may have read the new
        one already - so the request is worth sending again with it."""
        with self._lock:
            self._load()
            return bool(self._text) and self._text != sent

    def __str__(self):
        return self.text()

    def __format__(self, spec):
        return format(self.text(), spec)

    def __bool__(self):
        return bool(self.text())

    def __repr__(self):
        return f"Token({self.path!r})"   # never the token itself
