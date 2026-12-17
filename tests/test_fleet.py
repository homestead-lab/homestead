"""Linked clusters: signing, linking, unlinking, and relaying a request."""
import importlib.util
import io
import json
import socket
import ssl
import sys
import threading
import time
import unittest
import urllib.parse
from unittest import mock
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1] / "server"
sys.path.insert(0, str(SERVER))
from fakes.kube import Kube
from rebind import keep_bound


def fresh_module(name):
    """A separate copy of homestead_fleet: one per pretend cluster."""
    spec = importlib.util.spec_from_file_location(name, SERVER / "homestead_fleet.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Api:
    """One pretend cluster's Kubernetes API: its own fake (tests/fakes/kube.py).
    The modules are bound straight to that fake's transport, as there are
    several clusters side by side and the shared fake's context patches the one
    client the app has."""

    def __init__(self):
        self.kube = Kube()

    def get(self, path, **_):
        return self.kube("GET", path)

    def send(self, method, path, body=None, ctype="application/json", **_):
        return self.kube(method, path, body, ctype)

    def object(self, path):
        return self.kube.object(path)

    def stored(self):
        """Everything written to it, of any kind, and what it keeps, as text."""
        return json.dumps(self.kube.writes) + "".join(
            json.dumps(self.get(f"/api/v1/namespaces/lab/{kind}")) for kind in ("configmaps", "secrets"))


class Cluster:
    def __init__(self, name, url, network):
        self.name, self.url, self.kube = name, url, Api()
        self.fleet = fresh_module(f"fleet_{name}")
        self.fleet.bind(self.kube.get, self.kube.send, "lab", "2.8.300",
                        site=lambda: name.title(), address=lambda: url)
        self.admin_token = f"token-{name}"
        network[url] = self

    # What the Homestead HTTP server would do with each fleet call.
    def serve(self, method, path, body, token, headers):
        target = urllib.parse.urlparse(path)
        raw = json.dumps(body).encode() if body is not None else b""
        who = None
        if headers.get(self.fleet.H_FROM):
            who = self.fleet.verify(headers, method, target.path + (f"?{target.query}" if target.query else ""), raw)
        elif token != self.admin_token:
            raise ValueError("not signed in")
        if target.path == "/api/fleet":
            return self.fleet.summary()
        if target.path == "/api/fleet/hello":
            return self.fleet.hello()
        if target.path == "/api/fleet/state":
            return self.fleet.shared_state()
        if target.path == "/api/fleet/accept":
            return self.fleet.accept(body)
        if target.path == "/api/fleet/sync":
            assert who, "sync must be signed"
            return self.fleet.adopt(body, who["sender"])
        if target.path == "/api/whoami":
            return who
        raise ValueError(f"no route {path}")


def wire(clusters):
    """Every cluster's HTTP calls reach the others' serve()."""
    network = {c.url: c for c in clusters}
    for cluster in clusters:
        def fake_json(url, method, path, body=None, token="", headers=None, timeout=15, _net=network,
                      _fleet=cluster.fleet):
            there = _net.get(url.rstrip("/"))
            if there is None or getattr(there, "down", False):
                raise _fleet.Unreachable(f"no answer from {url}")
            if path == "/api/auth/login":
                if body["password"] != "secret":
                    raise ValueError("wrong password")
                response = type("R", (), {"headers": {"Set-Cookie": f"homestead_session={there.admin_token}; Path=/"}})()
                return {"ok": True}, response
            try:
                return there.serve(method, path, body, token, headers or {}), None
            except PermissionError as error:
                raise ValueError(str(error)) from error
        cluster.fleet._json = fake_json


class SigningTests(unittest.TestCase):
    def setUp(self):
        self.a = Cluster("loft", "https://10.0.0.1:8088", {})
        self.b = Cluster("shed", "https://10.0.0.2:8088", {})
        wire([self.a, self.b])
        self.a.fleet.join(self.b.url, "admin", "secret")

    def test_a_signed_request_says_who_it_is_for(self):
        headers = self.a.fleet.sign("POST", "/api/workloads/restart", b'{"name":"x"}', "robin", "operator")
        who = self.b.fleet.verify(headers, "POST", "/api/workloads/restart", b'{"name":"x"}')
        self.assertEqual("fleet:loft:robin", who["user"])
        self.assertEqual("operator", who["role"])

    def test_homestead_itself_is_admin(self):
        headers = self.a.fleet.sign("GET", "/api/move/inventory")
        who = self.b.fleet.verify(headers, "GET", "/api/move/inventory")
        self.assertEqual(("fleet:loft", "admin"), (who["user"], who["role"]))

    def test_an_altered_body_is_refused(self):
        headers = self.a.fleet.sign("POST", "/api/vm/delete", b'{"name":"a"}')
        with self.assertRaises(PermissionError):
            self.b.fleet.verify(headers, "POST", "/api/vm/delete", b'{"name":"b"}')

    def test_another_path_is_refused(self):
        headers = self.a.fleet.sign("POST", "/api/vm/start", b"")
        with self.assertRaises(PermissionError):
            self.b.fleet.verify(headers, "POST", "/api/vm/delete", b"")

    def test_a_request_cannot_be_used_twice(self):
        headers = self.a.fleet.sign("POST", "/api/vm/start", b"")
        self.b.fleet.verify(headers, "POST", "/api/vm/start", b"")
        with self.assertRaises(PermissionError):
            self.b.fleet.verify(headers, "POST", "/api/vm/start", b"")

    def test_an_old_request_is_refused(self):
        headers = self.a.fleet.sign("GET", "/api/nodes")
        headers[self.a.fleet.H_TIME] = str(int(time.time()) - 900)
        with self.assertRaises(PermissionError):
            self.b.fleet.verify(headers, "GET", "/api/nodes")

    def test_an_unknown_role_is_refused(self):
        headers = self.a.fleet.sign("GET", "/api/nodes", b"", "robin", "root")
        with self.assertRaises(PermissionError):
            self.b.fleet.verify(headers, "GET", "/api/nodes")

    def test_an_unlinked_homestead_is_refused(self):
        stranger = Cluster("barn", "https://10.0.0.9:8088", {})
        stranger.fleet._ensure()
        headers = stranger.fleet.sign("GET", "/api/nodes")
        with self.assertRaises(PermissionError):
            self.b.fleet.verify(headers, "GET", "/api/nodes")


class LinkingTests(unittest.TestCase):
    def setUp(self):
        self.a = Cluster("loft", "https://10.0.0.1:8088", {})
        self.b = Cluster("shed", "https://10.0.0.2:8088", {})
        self.c = Cluster("garage", "https://10.0.0.3:8088", {})
        wire([self.a, self.b, self.c])

    def ids(self, cluster):
        return sorted(m["id"] for m in cluster.fleet.members())

    def test_linking_gives_both_the_same_members_and_key(self):
        result = self.a.fleet.join(self.b.url, "admin", "secret")
        self.assertEqual("shed", result["member"]["handle"])
        self.assertEqual(self.ids(self.a), self.ids(self.b))
        self.assertEqual(self.a.fleet._load()[1], self.b.fleet._load()[1])
        self.assertEqual(self.b.url, self.a.fleet.member("shed")["url"])
        self.assertEqual(self.a.url, self.b.fleet.member("loft")["url"])

    def test_the_password_is_not_kept(self):
        self.a.fleet.join(self.b.url, "admin", "secret")
        stored = self.a.kube.stored() + self.b.kube.stored()
        self.assertNotIn("secret", stored.replace("secrets", ""))

    def test_a_wrong_password_links_nothing(self):
        with self.assertRaises(ValueError):
            self.a.fleet.join(self.b.url, "admin", "wrong")
        self.assertEqual(1, len(self.a.fleet.members()))

    def test_a_third_cluster_joins_everyone(self):
        self.a.fleet.join(self.b.url, "admin", "secret")
        self.b.fleet.join(self.c.url, "admin", "secret")
        self.assertEqual(3, len(self.ids(self.a)))
        self.assertEqual(self.ids(self.a), self.ids(self.b))
        self.assertEqual(self.ids(self.a), self.ids(self.c))
        headers = self.c.fleet.sign("GET", "/api/nodes")
        self.assertEqual("fleet:garage", self.a.fleet.verify(headers, "GET", "/api/nodes")["user"])

    def test_an_already_linked_cluster_cannot_be_pulled_into_another_group(self):
        self.b.fleet.join(self.c.url, "admin", "secret")
        with self.assertRaises(ValueError) as caught:
            self.a.fleet.join(self.b.url, "admin", "secret")
        self.assertIn("already linked", str(caught.exception))

    def test_unlinking_changes_the_key_and_the_one_leaving_stands_alone(self):
        self.a.fleet.join(self.b.url, "admin", "secret")
        self.a.fleet.join(self.c.url, "admin", "secret")
        old = self.a.fleet._load()[1]
        result = self.a.fleet.remove(self.c.fleet.self_id())
        self.assertTrue(result["told"])
        self.assertEqual([], result["missed"])
        self.assertEqual(2, len(self.a.fleet.members()))
        self.assertEqual(self.ids(self.a), self.ids(self.b))
        self.assertEqual(1, len(self.c.fleet.members()))
        self.assertNotEqual(old, self.a.fleet._load()[1])
        self.assertEqual(self.a.fleet._load()[1], self.b.fleet._load()[1])
        headers = self.c.fleet.sign("GET", "/api/nodes")
        with self.assertRaises(PermissionError):
            self.a.fleet.verify(headers, "GET", "/api/nodes")

    def test_leaving_keeps_the_others_linked_under_a_key_the_leaver_lacks(self):
        self.a.fleet.join(self.b.url, "admin", "secret")
        self.a.fleet.join(self.c.url, "admin", "secret")
        self.c.fleet.leave()
        self.assertEqual(self.ids(self.a), self.ids(self.b))
        self.assertEqual(2, len(self.ids(self.a)))
        self.assertEqual(self.a.fleet._load()[1], self.b.fleet._load()[1])
        self.assertNotEqual(self.a.fleet._load()[1], self.c.fleet._load()[1])

    def test_a_member_that_missed_a_change_catches_up(self):
        self.a.fleet.join(self.b.url, "admin", "secret")
        self.b.down = True
        self.a.fleet.join(self.c.url, "admin", "secret")
        self.b.down = False
        self.assertEqual(2, len(self.b.fleet.members()))
        self.b.fleet._status.clear()
        view = self.b.fleet.summary()
        self.assertEqual(3, len(view["members"]))
        self.assertTrue(all(m["reachable"] for m in view["members"]))

    def test_the_address_follows_homestead_onto_its_vip(self):
        where = {"url": self.a.url}
        self.a.fleet.bind(self.a.kube.get, self.a.kube.send, "lab", "2.8.300", site=lambda: "Loft",
                          address=lambda: where["url"], earlier=lambda: ("https://10.0.0.1:8088",))
        self.a.fleet.join(self.b.url, "admin", "secret")
        self.assertEqual("https://10.0.0.1:8088", self.b.fleet.member("loft")["url"])
        # Homestead moved onto its VIP: the node's address it was given gives way.
        where["url"] = "https://10.0.0.200:8088"

        self.a.fleet.summary()
        self.assertEqual("https://10.0.0.1:8088", self.b.fleet.member("loft")["url"],
                         "looking at the list changes nothing; the leader's loop does")
        self.assertEqual("https://10.0.0.200:8088", self.a.fleet.follow_address())
        self.assertEqual("https://10.0.0.200:8088", self.a.fleet.summary()["address"])
        self.assertEqual("https://10.0.0.200:8088", self.b.fleet.member("loft")["url"], "the others are told")
        # An address an admin typed is theirs.
        self.a.fleet.set_address("http://loft.lan:8088")
        where["url"] = "https://10.0.0.201:8088"
        self.assertEqual("", self.a.fleet.follow_address())
        self.assertEqual("http://loft.lan:8088", self.a.fleet.summary()["address"])
        # A VIP changed under it: the old VIP gives way to the new one.
        self.a.fleet.set_address("https://10.0.0.200:8088")
        self.assertEqual("https://10.0.0.201:8088", self.a.fleet.follow_address(("https://10.0.0.200:8088",)))

    def test_the_summary_says_who_answers(self):
        self.a.fleet.join(self.b.url, "admin", "secret")
        self.b.down = True
        view = self.a.fleet.summary()
        mine = next(m for m in view["members"] if m["self"])
        theirs = next(m for m in view["members"] if not m["self"])
        self.assertTrue(view["linked"])
        self.assertEqual("Loft", mine["name"])
        self.assertFalse(theirs["reachable"])
        self.assertIn("no answer", theirs["error"])


class RelayTests(unittest.TestCase):
    def setUp(self):
        self.a = Cluster("loft", "http://127.0.0.1:1", {})
        self.b = Cluster("shed", "http://127.0.0.1:2", {})
        wire([self.a, self.b])
        # Real servers on the loopback: plain http://, agreed to as the Link dialog's tick does.
        self.a.fleet.join(self.b.url, "admin", "secret", plain_ok=True)

    def test_the_request_loses_cookies_and_gains_a_signature(self):
        head = self.a.fleet.request_head(
            "POST", "/api/vm/start", "10.0.0.2:8088",
            {"Cookie": "homestead_session=abc", "Cf-Ray": "1", "X-Homestead-Auth": "1",
             "Content-Type": "application/json", "Connection": "keep-alive"},
            b"{}", self.a.fleet.sign("POST", "/api/vm/start", b"{}", "robin", "operator")).decode()
        self.assertIn("POST /api/vm/start HTTP/1.1", head)
        self.assertIn("Host: 10.0.0.2:8088", head)
        self.assertNotIn("homestead_session", head)
        self.assertNotIn("Cf-Ray", head)
        self.assertIn("X-Homestead-Auth: 1", head)
        self.assertIn("Connection: close", head)
        self.assertIn("Content-Length: 2", head)
        self.assertIn("X-Homestead-Fleet-User: robin", head)

    def test_the_callers_own_credentials_are_not_passed_on(self):
        head = self.a.fleet.request_head(
            "GET", "/api/overview", "10.0.0.2:8088",
            {"Authorization": "Bearer hsk_secret", "authorization": "Basic dXNlcjpwdw==",
             "Proxy-Authorization": "Basic x", "Accept": "application/json"},
            b"", self.a.fleet.sign("GET", "/api/overview", b"", "robin", "viewer")).decode()
        self.assertNotIn("hsk_secret", head)
        self.assertNotIn("dXNlcjpwdw", head)
        self.assertNotIn("uthorization:", head)
        self.assertIn("Accept: application/json", head)
        self.assertIn("X-Homestead-Fleet-User: robin", head, "the signature says who is asking instead")

    def test_a_console_keeps_its_upgrade(self):
        head = self.a.fleet.request_head("GET", "/api/console?pod=x", "h", {"Upgrade": "websocket",
                                         "Sec-WebSocket-Key": "k"}, b"", {}, websocket=True).decode()
        self.assertIn("Upgrade: websocket", head)
        self.assertIn("Connection: Upgrade", head)
        self.assertIn("Sec-WebSocket-Key: k", head)

    def test_the_answer_cannot_set_this_origins_cookies(self):
        out, upgrade = self.a.fleet.response_head(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nSet-Cookie: homestead_session=theirs\r\n"
            b"Connection: keep-alive", ["homestead_session=ours; Path=/"])
        text = out.decode()
        self.assertFalse(upgrade)
        self.assertNotIn("theirs", text)
        self.assertIn("Set-Cookie: homestead_session=ours; Path=/", text)
        self.assertIn("Connection: close", text)
        self.assertNotIn("keep-alive", text)

    def test_a_request_is_relayed_and_answered(self):
        received = {}
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]

        def serve():
            conn, _ = listener.accept()
            data = b""
            while b"\r\n\r\n" not in data:
                data += conn.recv(4096)
            head, _, body = data.partition(b"\r\n\r\n")
            received["head"] = head.decode()
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 11\r\n\r\n{\"ok\":true}")
            conn.close()
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.a.fleet.member("shed")["url"]  # present
        state, key = self.a.fleet._load()
        for m in state["members"]:
            if m["handle"] == "shed":
                m["url"] = f"http://127.0.0.1:{port}"

        class Handler:
            command, path = "GET", "/api/nodes?x=1"
            headers = {"Accept": "application/json", "Cookie": "homestead_session=abc"}
            wfile = io.BytesIO()
            close_connection = False
        handler = Handler()
        self.a.fleet.forward(handler, "shed", b"", "robin", "viewer", ["homestead_session=new; Path=/"])
        thread.join(2)
        listener.close()
        answer = handler.wfile.getvalue().decode()
        self.assertTrue(answer.startswith("HTTP/1.1 200 OK"))
        self.assertTrue(answer.endswith('{"ok":true}'))
        self.assertIn("Set-Cookie: homestead_session=new", answer)
        self.assertTrue(handler.close_connection)
        self.assertIn("GET /api/nodes?x=1 HTTP/1.1", received["head"])
        self.assertIn("X-Homestead-Fleet-Role: viewer", received["head"])
        self.assertNotIn("homestead_session", received["head"])

    def test_a_console_is_piped_both_ways(self):
        received = {}
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]

        def serve():
            conn, _ = listener.accept()
            data = b""
            while b"\r\n\r\n" not in data:
                data += conn.recv(4096)
            received["head"] = data.decode()
            conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
            typed = b""
            while True:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                typed += chunk
            conn.sendall(b"echo:" + typed)
            conn.close()
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        for m in self.a.fleet._load()[0]["members"]:
            if m["handle"] == "shed":
                m["url"] = f"http://127.0.0.1:{port}"

        class Handler:
            command, path = "GET", "/api/vm/console?vm=x&hs_cluster=b"
            headers = {"Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Key": "k",
                       "Origin": "https://homestead.example", "Host": "homestead.example"}
            rfile = io.BufferedReader(io.BytesIO(b"ls -la"))
            wfile = io.BytesIO()
        handler = Handler()
        self.a.fleet.forward(handler, "shed", b"", "robin", "operator")
        thread.join(3)
        listener.close()
        answer = handler.wfile.getvalue().decode()
        self.assertIn("101 Switching Protocols", answer)
        self.assertIn("Connection: Upgrade", answer)
        self.assertTrue(answer.endswith("echo:ls -la"))
        self.assertIn("Sec-WebSocket-Key: k", received["head"])
        # The member checks its own origin; the browser's was checked here.
        self.assertIn(f"Origin: http://127.0.0.1:{port}", received["head"])
        self.assertNotIn("homestead.example", received["head"].split("Host:")[0])

    def test_an_action_on_one_linked_cluster_does_not_carry_its_version(self):
        """Updating a linked cluster first, this one last: the updated member's
        version must not tell this page that it was updated (and reload it)."""
        head = b"HTTP/1.1 200 OK\r\nX-Homestead-Version: 2.8.331\r\nContent-Type: application/json"
        kept, _ = self.a.fleet.response_head(head)
        dropped, _ = self.a.fleet.response_head(head, keep_version=False)
        # The cluster picked in the top bar serves the page: its version is the page's.
        self.assertIn(b"X-Homestead-Version: 2.8.331", kept)
        self.assertNotIn(b"X-Homestead-Version", dropped)
        self.assertIn(b"Content-Type: application/json", dropped)

    def test_a_console_through_a_proxy_is_checked_as_a_local_one(self):
        """Behind a tunnel that rewrites Host, a local console passes on
        X-Forwarded-Host; a console relayed to a linked cluster must too."""
        class Handler:
            command, path = "GET", "/api/vm/console?vm=x&hs_cluster=b"
            headers = {"Upgrade": "websocket", "Origin": "https://homestead.example.com",
                       "Host": "127.0.0.1:8080", "X-Forwarded-Host": "homestead.example.com"}
            wfile = io.BytesIO()
        # Past the origin check, it only fails to reach the (unanswering) member.
        with self.assertRaises(self.a.fleet.Unreachable):
            self.a.fleet.forward(Handler(), "shed", b"")

        class Elsewhere(Handler):
            headers = {**Handler.headers, "Origin": "https://evil.example"}
        with self.assertRaises(PermissionError):
            self.a.fleet.forward(Elsewhere(), "shed", b"")

    def test_a_console_from_another_site_is_refused_before_relaying(self):
        class Handler:
            command, path = "GET", "/api/console?pod=x"
            headers = {"Upgrade": "websocket", "Origin": "https://evil.example", "Host": "homestead.example"}
            wfile = io.BytesIO()
        with self.assertRaises(PermissionError):
            self.a.fleet.forward(Handler(), "shed", b"")

    def test_a_cluster_that_does_not_answer_raises_before_anything_is_sent(self):
        class Handler:
            command, path, headers = "GET", "/", {}
            wfile = io.BytesIO()
        handler = Handler()
        with self.assertRaises(self.a.fleet.Unreachable):
            self.a.fleet.forward(handler, "shed", b"")
        self.assertEqual(b"", handler.wfile.getvalue())


class MoveClientTests(unittest.TestCase):
    def test_linked_clusters_are_move_sources_without_a_password(self):
        import homestead_move as move
        import homestead_names as NAMES
        keep_bound(self, move, NAMES)   # move.bind() hands its reader to NAMES
        a = Cluster("loft", "https://10.0.0.1:8088", {})
        b = Cluster("shed", "https://10.0.0.2:8088", {})
        wire([a, b])
        a.fleet.join(b.url, "admin", "secret")
        move.bind(a.kube.get, a.kube.send, "lab", "2.8.300")
        move.FLEET = a.fleet
        try:
            rows = move.list_clusters()
            self.assertEqual(["shed"], [row["name"] for row in rows])
            self.assertTrue(rows[0]["fleet"])
            with self.assertRaises(ValueError):
                move.remove_cluster("shed")
            self.assertIsNone(a.kube.object("/api/v1/namespaces/lab/configmaps/homestead-clusters"))
        finally:
            move.FLEET = None


if __name__ == "__main__":
    unittest.main()


class LegacyClusterTests(unittest.TestCase):
    """Clusters added for moves, with a stored account, before linking existed."""

    def setUp(self):
        import homestead_move as move
        import homestead_names as NAMES
        keep_bound(self, move, NAMES)   # move.bind() hands its reader to NAMES
        self.move = move
        self.a = Cluster("loft", "https://10.0.0.1:8088", {})
        self.b = Cluster("shed", "https://10.0.0.2:8088", {})
        wire([self.a, self.b])
        move.bind(self.a.kube.get, self.a.kube.send, "lab", "2.8.300")
        move.FLEET = self.a.fleet
        self.addCleanup(setattr, move, "FLEET", None)
        move.add_cluster("oldshed", self.b.url, "admin", "secret")

    def test_an_old_cluster_is_listed_for_linking(self):
        rows = self.move.legacy_clusters()
        self.assertEqual(["oldshed"], [row["name"] for row in rows])
        self.assertIsNone(rows[0]["linked_as"])

    def test_linking_it_uses_the_stored_account_then_forgets_the_password(self):
        result = self.move.link_legacy("oldshed")
        self.assertEqual("shed", result["member"]["handle"])
        self.assertEqual(2, len(self.b.fleet.members()))
        self.assertIsNone(self.a.kube.object("/api/v1/namespaces/lab/secrets/homestead-cluster-oldshed"))
        self.assertEqual([], self.move.legacy_clusters())
        # Listed once, as linked; the old name still reaches it for moves that recorded it.
        self.assertEqual(["shed"], [row["name"] for row in self.move.list_clusters()])
        row = self.move._cluster("oldshed")
        self.assertTrue(row["fleet"])
        self.assertEqual(self.b.url, row["url"])

    def test_one_already_linked_under_another_name_is_not_linked_twice(self):
        self.a.fleet.join(self.b.url, "admin", "secret")
        self.assertEqual("shed", self.move.legacy_clusters()[0]["linked_as"]["name"].lower())
        with mock.patch.object(self.a.fleet, "join") as join:
            self.move.link_legacy("oldshed")
        join.assert_not_called()
        self.assertEqual(["shed"], [row["name"] for row in self.move.list_clusters()])


class PlainHttpConsentTests(unittest.TestCase):
    """Linking sends the admin password there and the clusters' key; unlinking
    and leaving send a new key to the rest. Over plain http:// the server does
    that only when the request says the person agreed (#602)."""

    def setUp(self):
        self.a = Cluster("loft", "https://198.51.100.1:8443", {})
        self.b = Cluster("shed", "http://198.51.100.2:8088", {})
        self.c = Cluster("garage", "https://198.51.100.3:8443", {})
        wire([self.a, self.b, self.c])

    def test_linking_a_plain_address_without_consent_sends_nothing(self):
        with self.assertRaisesRegex(ValueError, "unencrypted.*plain http://"):
            self.a.fleet.join(self.b.url, "admin", "secret")
        self.assertEqual([], self.b.fleet.members(), "the password and key were never sent there")
        self.assertEqual([self.a.fleet.self_id()], [m["id"] for m in self.a.fleet.members()], "nothing was linked")

    def test_with_consent_it_links(self):
        self.a.fleet.join(self.b.url, "admin", "secret", plain_ok=True)
        self.assertEqual(2, len(self.b.fleet.members()))

    def test_this_clusters_own_plain_address_needs_consent_too(self):
        with self.assertRaisesRegex(ValueError, "plain http://"):
            self.a.fleet.join(self.c.url, "admin", "secret", own_url="http://198.51.100.1:8088")

    def test_unlinking_sends_a_new_key_to_a_plain_member_only_with_consent(self):
        self.a.fleet.join(self.b.url, "admin", "secret", plain_ok=True)
        self.a.fleet.join(self.c.url, "admin", "secret")
        with self.assertRaisesRegex(ValueError, "(?i)shed.*plain http://"):
            self.a.fleet.remove(self.c.fleet.self_id())
        self.assertEqual(3, len(self.a.fleet.members()), "nothing changed")
        self.a.fleet.remove(self.c.fleet.self_id(), plain_ok=True)
        self.assertEqual(2, len(self.a.fleet.members()))

    def test_leaving_sends_a_new_key_to_a_plain_member_only_with_consent(self):
        self.a.fleet.join(self.b.url, "admin", "secret", plain_ok=True)
        self.a.fleet.join(self.c.url, "admin", "secret")
        with self.assertRaisesRegex(ValueError, "(?i)shed.*plain http://"):
            self.c.fleet.leave()
        self.assertEqual(3, len(self.c.fleet.members()), "nothing changed")
        self.c.fleet.leave(plain_ok=True)
        self.assertEqual(1, len(self.c.fleet.members()))

    def test_https_only_needs_no_consent(self):
        self.a.fleet.join(self.c.url, "admin", "secret")
        self.a.fleet.remove(self.c.fleet.self_id())


class _Trickle(__import__("http.server").server.BaseHTTPRequestHandler):
    """Headers at once, then the body a byte every 0.1 s (or all of it)."""
    body = b'{"ok": true}'
    drip = True

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        if not self.drip:
            self.wfile.write(self.body)
            return
        try:
            while not self.server.stop.wait(0.1):
                self.wfile.write(b" ")
                self.wfile.flush()
        except OSError:
            pass

    def log_message(self, *args):
        pass


class MemberAnswerBoundTests(unittest.TestCase):
    """A linked member's answer was read whole, with a per-wait timeout."""

    def serve(self, **kind):
        import http.server
        handler = type("H", (_Trickle,), kind)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        server.daemon_threads = True
        server.stop = threading.Event()
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.stop.set)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def test_a_trickling_answer_ends_at_one_deadline(self):
        fleet = fresh_module("fleet_trickle")
        url = self.serve()
        started = time.monotonic()
        with self.assertRaises(fleet.Unreachable):
            fleet._json(url, "GET", "/api/fleet/hello", timeout=0.5)
        self.assertLess(time.monotonic() - started, 2.0)

    def test_an_answer_past_the_cap_is_refused(self):
        fleet = fresh_module("fleet_large")
        url = self.serve(drip=False, body=b'{"rows": "' + b"x" * 5000 + b'"}')
        with mock.patch.object(fleet, "ANSWER_MAX_BYTES", 1000), self.assertRaises(ValueError) as caught:
            fleet._json(url, "GET", "/api/workloads", timeout=2)
        self.assertIn("larger than", str(caught.exception))
        self.assertEqual({"ok": True}, fleet._json(self.serve(drip=False), "GET", "/api/fleet/hello", timeout=2)[0])

    def test_the_fleet_page_waits_once_for_all_members_not_once_each(self):
        a = Cluster("loft", "https://10.0.0.1:8088", {})
        b = Cluster("shed", "https://10.0.0.2:8088", {})
        c = Cluster("garage", "https://10.0.0.3:8088", {})
        wire([a, b, c])
        a.fleet.join(b.url, "admin", "secret")
        a.fleet.join(c.url, "admin", "secret")
        release = threading.Event()
        self.addCleanup(release.set)

        def stuck(target):
            release.wait(30)
            return {}
        started = time.monotonic()
        with mock.patch.object(a.fleet, "check", stuck), mock.patch.object(a.fleet, "SUMMARY_WAIT", 0.3):
            view = a.fleet.summary()
        self.assertLess(time.monotonic() - started, 0.55, "joined one after another")
        self.assertEqual(3, len(view["members"]))


class MemberCallDeadlineTests(unittest.TestCase):
    """urllib's timeout is per wait on the socket: a member that sent its TLS
    handshake, status line, headers or refusal a byte at a time held the call
    (the Fleet page, a link or a remove) for as long as it kept sending. A real
    local socket trickles here, as in the Uptime tests (#1018)."""

    def far_end(self, speak):
        """A port whose every connection is handed to speak(conn, stop)."""
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(5)
        stop = threading.Event()
        self.addCleanup(stop.set)
        self.addCleanup(listener.close)

        def run(conn):
            try:
                speak(conn, stop)
            except OSError:
                pass
            finally:
                conn.close()

        def accept():
            while not stop.is_set():
                try:
                    conn, _ = listener.accept()
                except OSError:
                    return
                threading.Thread(target=run, args=(conn,), daemon=True).start()
        threading.Thread(target=accept, daemon=True).start()
        return listener.getsockname()[1]

    def within_the_deadline(self, ask):
        """What ask() returned or raised, asserting it ended by the 0.5 s
        deadline; on a worker thread, so a call that keeps reading fails the
        test instead of hanging the run."""
        outcome = []

        def run():
            try:
                outcome.append(ask())
            except Exception as error:      # noqa: BLE001 - the test reads what came out
                outcome.append(error)
        started = time.monotonic()
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(5)
        self.assertFalse(worker.is_alive(), "the call is still reading")
        self.assertLess(time.monotonic() - started, 1.5, "the deadline is 0.5 s")
        return outcome[0]

    def ends_by_the_deadline(self, speak, scheme="http", method="GET", said="no answer within 0.5 seconds",
                             refused=False):
        fleet = fresh_module("fleet_deadline")
        url = f"{scheme}://127.0.0.1:{self.far_end(speak)}"
        outcome = self.within_the_deadline(lambda: fleet._json(
            url, method, "/api/fleet/state", {} if method == "POST" else None, timeout=0.5))
        self.assertIsInstance(outcome, ValueError if refused else fleet.Unreachable)
        self.assertEqual(said, str(outcome))

    def test_a_member_that_accepts_and_never_answers_ends_by_the_deadline(self):
        self.ends_by_the_deadline(lambda conn, stop: stop.wait(10))

    def test_a_member_that_trickles_its_status_line_ends_by_the_deadline(self):
        def speak(conn, stop):
            conn.recv(4096)
            for byte in b"HTTP/1.1 200 OK\r\n" * 50:
                if stop.wait(0.1):
                    return
                conn.sendall(bytes([byte]))
        self.ends_by_the_deadline(speak)

    def test_a_member_that_trickles_its_headers_ends_by_the_deadline(self):
        def speak(conn, stop):
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 200 OK\r\n")
            while not stop.wait(0.1):
                conn.sendall(b"X")
        self.ends_by_the_deadline(speak, method="POST")

    def test_a_redirect_to_a_far_end_that_trickles_its_headers_ends_by_the_deadline(self):
        """The connection a followed redirect makes is watched like the first one."""
        def slow(conn, stop):
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 200 OK\r\n")
            while not stop.wait(0.1):
                conn.sendall(b"X")
        there = self.far_end(slow)

        def moved(conn, stop):
            conn.recv(4096)
            conn.sendall(f"HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:{there}/api/fleet/state\r\n"
                         "Content-Length: 0\r\nConnection: close\r\n\r\n".encode())
        self.ends_by_the_deadline(moved)

    def trickled_refusal(self, status):
        def speak(conn, stop):
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 " + status + b"\r\nContent-Type: application/json\r\n"
                         b"Content-Length: 4000\r\n\r\n{\"error\": \"")
            while not stop.wait(0.1):
                conn.sendall(b"x")
        return speak

    def test_a_refusal_whose_reason_trickles_ends_by_the_deadline_and_stays_a_refusal(self):
        # Its status line arrived: the member answered, so a refused sign-in
        # does not read as a member out of reach. The cut reason is dropped.
        self.ends_by_the_deadline(self.trickled_refusal(b"403 Forbidden"), said="HTTP 403", refused=True)

    def test_a_failure_whose_reason_trickles_ends_by_the_deadline_as_not_answering(self):
        self.ends_by_the_deadline(self.trickled_refusal(b"503 Service Unavailable"), said="HTTP 503")

    def test_a_tls_member_that_trickles_its_handshake_ends_by_the_deadline(self):
        def speak(conn, stop):
            conn.recv(4096)                       # the ClientHello
            # A 16 KiB handshake record opening a ServerHello, then a byte at a time.
            conn.sendall(b"\x16\x03\x03\x40\x00" + b"\x02\x00\x3f\xfc")
            while not stop.wait(0.1):
                conn.sendall(b"\x00")
        self.ends_by_the_deadline(speak, scheme="https")

    def test_a_tls_member_that_trickles_its_headers_after_the_handshake_ends_by_the_deadline(self):
        """Every real member is https: the watchdog must hold the TLS socket,
        which takes the descriptor over from the plain one when it wraps it.
        (Python already caps the handshake itself; the headers it does not.)"""
        import tempfile
        from test_real_answers import _certificate
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        cert, key = _certificate(folder.name)
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.load_cert_chain(cert, key)
        shaken = threading.Event()

        def speak(conn, stop):
            with server.wrap_socket(conn, server_side=True) as tls:
                shaken.set()
                tls.recv(4096)
                tls.sendall(b"HTTP/1.1 200 OK\r\n")
                while not stop.wait(0.1):
                    tls.sendall(b"X")
        made = ssl.create_default_context
        with mock.patch.object(ssl, "create_default_context", lambda *a, **k: made(cafile=cert)):
            self.ends_by_the_deadline(speak, scheme="https")
        self.assertTrue(shaken.is_set(), "the handshake finished: the headers are what trickled")

    def test_a_call_leaves_no_watchdog_running(self):
        def speak(conn, stop):
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}")
        fleet = fresh_module("fleet_tidy")
        before = set(threading.enumerate())
        self.assertEqual({}, fleet._json(f"http://127.0.0.1:{self.far_end(speak)}", "GET", "/api/fleet/hello",
                                         timeout=30)[0])
        timers = [t for t in threading.enumerate() if t not in before and isinstance(t, threading.Timer)]
        for timer in timers:
            timer.join(1)
        self.assertEqual([], [t for t in timers if t.is_alive()], "a 30 s watchdog outlived its call")

    def test_a_member_that_answers_in_time_is_read_whole(self):
        def speak(conn, stop):
            conn.recv(4096)
            for part in (b"HTTP/1.1 200 OK\r\n", b"Content-Type: application/json\r\n",
                         b"Content-Length: 11\r\n\r\n", b'{"ok":true}'):
                conn.sendall(part)
                stop.wait(0.05)
        fleet = fresh_module("fleet_in_time")
        payload, response = fleet._json(f"http://127.0.0.1:{self.far_end(speak)}", "GET", "/api/fleet/hello",
                                        timeout=2)
        self.assertEqual({"ok": True}, payload)
        self.assertEqual("application/json", response.headers.get("Content-Type"))

    def test_a_refusal_in_time_still_gives_its_reason(self):
        def speak(conn, stop):
            conn.recv(4096)
            body = b'{"error": "wrong password"}'
            conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Type: application/json\r\n"
                         b"Content-Length: %d\r\n\r\n%s" % (len(body), body))
        fleet = fresh_module("fleet_refusal")
        with self.assertRaises(ValueError) as caught:
            fleet._json(f"http://127.0.0.1:{self.far_end(speak)}", "GET", "/api/fleet", timeout=2)
        self.assertEqual("wrong password", str(caught.exception))

    def test_a_call_to_a_member_that_runs_out_of_time_names_it(self):
        def speak(conn, stop):
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 200 OK\r\n")
            while not stop.wait(0.1):
                conn.sendall(b"X")
        fleet = fresh_module("fleet_call")
        target = {"id": "m-1", "name": "shed", "url": f"http://127.0.0.1:{self.far_end(speak)}"}
        with mock.patch.object(fleet, "sign", return_value={}):
            outcome = self.within_the_deadline(lambda: fleet.call(target, "GET", "/api/fleet/hello", timeout=0.5))
        self.assertIsInstance(outcome, fleet.Unreachable)
        self.assertEqual("shed: no answer within 0.5 seconds", str(outcome))


class SummaryStragglerTests(unittest.TestCase):
    """Members checked after a newer list was brought in were asked one by one
    on the request thread; a member whose check still runs was asked again."""

    def setUp(self):
        self.a = Cluster("loft", "https://10.0.0.1:8088", {})
        self.b = Cluster("shed", "https://10.0.0.2:8088", {})
        self.c = Cluster("garage", "https://10.0.0.3:8088", {})
        wire([self.a, self.b, self.c])
        self.release = threading.Event()
        self.addCleanup(self.release.set)

    def slow_for(self, fleet, slow_ids):
        real, asked = fleet.check, []

        def check(target):
            asked.append(target["id"])
            if target["id"] in slow_ids:
                self.release.wait(5)
                return {"at": time.time(), "reachable": True, "version": "late", "name": target.get("name"),
                        "revision": 0, "protocol": 0, "error": ""}
            return real(target)
        return check, asked

    def test_members_brought_in_by_a_newer_list_share_the_same_wait(self):
        self.a.fleet.join(self.b.url, "admin", "secret")
        self.b.down = True
        self.a.fleet.join(self.c.url, "admin", "secret")
        self.b.down = False
        self.b.fleet._status.clear()
        garage = self.c.fleet.self_id()
        check, _ = self.slow_for(self.b.fleet, {garage})
        started = time.monotonic()
        with mock.patch.object(self.b.fleet, "check", check), mock.patch.object(self.b.fleet, "SUMMARY_WAIT", 0.3):
            view = self.b.fleet.summary()
        self.assertLess(time.monotonic() - started, 1.5, "the newcomer was asked on the request thread")
        row = next(m for m in view["members"] if m["id"] == garage)
        self.assertEqual((True, "still checking"), (row["checking"], row["error"]))
        # The shape web/js/fleet.js reads as "still checking" rather than "not answering" (#1083).
        self.assertEqual((False, "", False), (row["reachable"], row["version"], row["answered"]))

    def test_a_member_whose_last_check_failed_keeps_that_answer_while_it_is_asked_again(self):
        # The last answer wins (#1083): only a member never heard from is "still checking".
        self.a.fleet.join(self.b.url, "admin", "secret")
        shed = self.b.fleet.self_id()
        self.b.down = True
        self.a.fleet._status.clear()
        failed = next(m for m in self.a.fleet.summary()["members"] if m["id"] == shed)
        self.assertEqual((False, False, True), (failed["reachable"], failed["checking"], failed["answered"]))
        self.b.down = False
        check, _ = self.slow_for(self.a.fleet, {shed})
        with mock.patch.object(self.a.fleet, "check", check), mock.patch.object(self.a.fleet, "SUMMARY_WAIT", 0.1):
            view = self.a.fleet.summary()
        row = next(m for m in view["members"] if m["id"] == shed)
        self.assertEqual((False, True, True), (row["reachable"], row["checking"], row["answered"]))
        self.assertEqual(failed["error"], row["error"])
        self.assertNotEqual("still checking", row["error"])
        self.release.set()

    def test_a_check_still_running_is_not_started_again(self):
        self.a.fleet.join(self.b.url, "admin", "secret")
        shed = self.b.fleet.self_id()
        check, asked = self.slow_for(self.a.fleet, {shed})
        with mock.patch.object(self.a.fleet, "check", check), mock.patch.object(self.a.fleet, "SUMMARY_WAIT", 0.1):
            first = self.a.fleet.summary()
            second = self.a.fleet.summary()
        self.assertEqual(1, asked.count(shed))
        for view in (first, second):
            row = next(m for m in view["members"] if m["id"] == shed)
            self.assertTrue(row["checking"])
        self.release.set()
