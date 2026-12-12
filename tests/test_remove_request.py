import hashlib
import json
import secrets
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from bh_server import web
from bh_server.store import Store


class RequestRemoval(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.store = Store(str(root / "accounts.sqlite"))
        self.addCleanup(self.store.close)
        server = web.serve(dict(web_host="127.0.0.1", web_port=0, public_url="http://localhost",
                                discord_client_id="123", discord_client_secret="dummy",
                                shared_access_db=str(root / "access.sqlite"), shared_access_owner="100"),
                           self.store, lambda *_: None)
        self.address = server.server_address
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.owner = self.login("100", "a")

    def request(self, path, client=("", "a"), expected=200, *, version=None, **form):
        conn = HTTPConnection(*self.address, timeout=4)
        try:
            conn.request("POST" if form else "GET", path, urlencode(form), {
                **({"X-Excalibur-Version": version} if version else {}),
                "X-Excalibur-Device": client[1] * 64, "Authorization": "Bearer " + client[0],
                "Content-Type": "application/x-www-form-urlencoded"})
            response = conn.getresponse()
            raw = response.read()
            self.assertEqual(response.status, expected, raw[:120])
            if expected == 302:
                return parse_qs(urlsplit(response.getheader("Location")).query)["state"][0]
            if path.startswith("/api/"):
                return json.loads(raw)
        finally:
            conn.close()

    def authorize(self, identity):
        verifier = secrets.token_hex(32)
        challenge = hashlib.sha256(verifier.encode()).hexdigest()
        state = self.request("/api/access/login?challenge=" + challenge, expected=302)
        with patch.object(web.discord, "user_for_code", return_value=dict(id=identity, name="user" + identity)):
            self.request("/callback?code=sample&state=" + state)
        return verifier

    def login(self, identity, device, expected=200):
        result = self.request("/api/access/exchange", ("", device), expected, verifier=self.authorize(identity))
        return result.get("token"), device

    def manage(self, action, expected=200, actor=None, target="200"):
        return self.request("/api/access/players", actor or self.owner, expected, action=action, discord_id=target)

    def test_launcher_required_for_all_roles(self):
        member = self.login("200", "b")
        admin = self.login("300", "c")
        self.manage("approve")
        self.manage("approve", target="300")
        self.manage("promote", target="300")
        with patch.object(web.urllib.request, "urlopen", side_effect=TimeoutError):
            for client in (self.owner, member, admin):
                self.request("/api/access/self", client)
                for version in (None, "20261212-0540cfbcb1", "invalid"):
                    self.request("/api/access/game-ticket", client, 426, version=version, post="1")
                ticket = self.request("/api/access/game-ticket", client, version=web.LauncherGate.minimum, post="1")
                self.assertTrue(ticket["token"])

    def test_new_release_replaces_cached_minimum(self):
        gate = web.LauncherGate()
        newer = "20261212-07abcdef01"
        with patch.object(web.urllib.request, "urlopen") as get:
            get.return_value.__enter__.return_value.read.return_value = json.dumps(dict(product="app", release=newer))
            self.assertFalse(gate.accepts(gate.minimum))
            self.assertTrue(gate.accepts(newer))
            self.assertEqual(get.call_count, 1)
            gate.next_check = 0
            get.side_effect = TimeoutError
            self.assertFalse(gate.accepts(gate.minimum))

    def test_replace_discord(self):
        old = self.login("200", "b")
        second = self.login("200", "b")
        account = self.store.account_for_token(old[0])
        waiting = self.authorize("200")
        self.login("300", "b", 403)
        self.assertEqual(len(self.request("/api/access/players", self.owner)), 2)
        self.assertTrue(self.manage("remove_request")["removed"])
        self.request("/api/access/exchange", ("", "b"), 202, verifier=waiting)
        for client in old, second:
            self.request("/api/access/self", client, 401)
            self.assertIsNone(self.store.account_for_token(client[0]))
        self.assertEqual(len(self.request("/api/access/players", self.owner)), 1)
        new = self.login("300", "b")
        self.assertEqual(self.request("/api/access/self", new)["status"], "pending")
        self.login("300", "c", 403)
        original = self.login("200", "c")
        self.assertEqual(self.store.account_for_token(original[0])["id"], account["id"])

    def test_permissions_and_status(self):
        self.login("200", "b")
        actor = self.login("300", "c")
        self.manage("approve", target="300")
        self.manage("remove_request", 403, actor)
        self.manage("promote", target="300")
        self.manage("remove_request", 403, actor, "100")
        for action in ("approve", "ban", "reject"):
            self.manage(action)
            self.manage("remove_request", 403)
            self.login("400", "b", 403)
        self.manage("reopen")
        self.manage("remove_request", actor=actor)
        self.manage("remove_request", 404)
