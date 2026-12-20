"""Signing in through server.py's real handler, with the accounts Secret on the
shared fake API (tests/fakes/kube.py): the real limiter, tokens and cookies."""
import base64
import hashlib
import hmac
import http.client
import importlib.util
import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SERVER = Path(__file__).resolve().parents[1] / "server"
sys.path.insert(0, str(SERVER))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_auth as AUTH
import homestead_kube as K
import homestead_signins as SIGNINS
import server
from fakes.kube import Kube
from rebind import keep_bound

PASSWORD = "correct-horse-battery"
ADDR = "192.0.2.50"


def another_copy():
    """homestead_auth as a second copy of Homestead holds it: the same accounts
    Secret, and nothing else shared."""
    spec = importlib.util.spec_from_file_location("homestead_auth_second_copy", SERVER / "homestead_auth.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.kget, module.ksend, module.NS = K.kget, K.ksend, AUTH.NS
    module.ITERATIONS = AUTH.ITERATIONS
    module.SECRET_NAME = AUTH.SECRET_NAME
    return module


def token_of_the_release_before(store, user, started=None, remember=False, expires=None):
    """A session token as Homestead made it before sessions had an id."""
    u, now = store["users"][user], int(time.time())
    payload = {"u": user, "v": u.get("ver", 1), "account": u["id"], "format": 2, "r": u.get("role", "admin"),
               "iat": int(started or now), "rem": bool(remember), "exp": int(expires or now + 12 * 3600)}
    raw = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    sig = hmac.new(store["signing_key"].encode(), raw.encode(), hashlib.sha256).digest()
    return f"{raw}.{base64.urlsafe_b64encode(sig).decode().rstrip('=')}"


def claims(token):
    raw = token.rsplit(".", 1)[0]
    return json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))


class Answer:
    def __init__(self, raw):
        head, _, body = raw.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        self.status = int(lines[0].split(" ")[1])
        self.headers = http.client.parse_headers(io.BytesIO("\r\n".join([*lines[1:], "", ""]).encode("latin-1")))
        self.set_cookies = self.headers.get_all("Set-Cookie") or []
        self.body = json.loads(body) if self.headers.get("Content-Type") == "application/json" else body


class Browser:
    """One browser: an address, and the cookies it was given, kept as a browser
    keeps them (replaced by name, dropped at Max-Age=0)."""

    def __init__(self, addr=ADDR, host="192.0.2.1", tls=False, **headers):
        self.addr, self.host, self.tls, self.headers, self.cookies = addr, host, tls, headers, {}

    def send(self, method, path, body=None, raw=None, cookie=None, **headers):
        data = raw if raw is not None else (b"" if body is None else json.dumps(body).encode())
        sent = {"Host": self.host, "User-Agent": "curl/8.4.0", "Content-Type": "application/json",
                "X-Homestead-Auth": "1", "Content-Length": str(len(data)), **self.headers, **headers}
        carried = cookie if cookie is not None else "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        if carried:
            sent["Cookie"] = carried
        if self.tls:
            sent["X-Forwarded-Proto"] = "https"
        text = "".join(f"{k}: {v}\r\n" for k, v in sent.items() if v is not None) + "\r\n"
        h = object.__new__(server.H)
        h.path, h.command = path, method
        h.request_version, h.requestline = "HTTP/1.1", f"{method} {path} HTTP/1.1"
        h.headers = http.client.parse_headers(io.BytesIO(text.encode("latin-1")))
        h.rfile, h.wfile = io.BytesIO(data), io.BytesIO()
        h.client_address, h.connection, h.close_connection = (self.addr, 40000), None, False
        getattr(h, f"do_{method}")()
        answer = Answer(h.wfile.getvalue())
        for line in answer.set_cookies:
            name, _, value = line.split(";", 1)[0].partition("=")
            if "Max-Age=0" in line:
                self.cookies.pop(name, None)
            else:
                self.cookies[name] = value
        return answer

    def sign_in(self, user="ada", password=PASSWORD, **body):
        return self.send("POST", "/api/auth/login", {"username": user, "password": password, **body})

    def signed_in(self):
        return self.send("GET", "/api/auth/state").body["user"]


class SignIn(unittest.TestCase):
    """The accounts ada (admin) and robin (viewer), and an empty limiter."""

    def setUp(self):
        self.dir = self.enterContext(tempfile.TemporaryDirectory())
        keep_bound(self, SIGNINS, AUTH, AUTH.NAMES)
        SIGNINS.bind(self.dir)
        self.kube = self.enterContext(Kube())
        self.enterContext(mock.patch.object(AUTH, "kget", K.kget))
        self.enterContext(mock.patch.object(AUTH, "ksend", K.ksend))
        self.enterContext(mock.patch.object(AUTH, "SECRET_NAME", lambda: "homestead-auth"))
        self.enterContext(mock.patch.object(AUTH, "ITERATIONS", 1000))
        self.fresh_copy()
        self.addCleanup(self.fresh_copy)
        AUTH.create_user("ada", PASSWORD, first_only=True)
        AUTH.create_user("robin", PASSWORD, role="viewer")

    def fresh_copy(self):
        """This copy as it starts: nothing kept in memory."""
        AUTH._attempts.clear()
        AUTH._store_cache.update(at=0, data=None, failed_at=0)

    def path(self):
        return f"/api/v1/namespaces/{AUTH.NS}/secrets/homestead-auth"

    def store(self):
        return json.loads(base64.b64decode(self.kube.object(self.path())["data"]["store.json"]))

    def counted(self, key):
        """How many attempts the accounts Secret holds for this counter."""
        return len(self.store().get("login_limits", {}).get(hashlib.sha256(key.encode()).hexdigest(), []))

    def wrong(self, browser, times, user="ada"):
        return [browser.sign_in(user, "not-the-password").body.get("error") for _ in range(times)]

    def history(self):
        return SIGNINS.history()
