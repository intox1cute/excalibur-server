"""Shared launcher admission and roles, keyed by verified Discord identity."""

import sqlite3
import hashlib
import secrets
import time
from contextlib import closing
from pathlib import Path


class Access:
    def __init__(self, path: Path, owner: str):
        self.path = path
        self.owner = owner
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS admission (
                discord_id TEXT PRIMARY KEY, discord_name TEXT NOT NULL,
                requested_at INTEGER NOT NULL, status TEXT NOT NULL, role TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS game_tickets (
                digest TEXT PRIMARY KEY, discord_id TEXT NOT NULL, expires INTEGER NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS discord_profiles (
                discord_id TEXT PRIMARY KEY, avatar TEXT
            )""")

            db.execute("""CREATE TABLE IF NOT EXISTS launcher_devices (
                discord_id TEXT PRIMARY KEY, device TEXT UNIQUE NOT NULL
            )""")

    def device_matches(self, identity: str, device: str) -> bool:
        # Polling must never recreate a deleted request or reclaim a released device.
        with closing(self.connect()) as db:
            return db.execute("SELECT 1 FROM launcher_devices JOIN admission USING(discord_id) "
                              "WHERE discord_id=? AND device=?", (identity, device)).fetchone() is not None

    def approved(self, identity: str) -> bool:
        return self.role(identity) is not None

    def role(self, identity: str) -> str | None:
        if identity == self.owner:
            return "owner"
        with closing(self.connect()) as db:
            row = db.execute("SELECT role FROM admission WHERE discord_id = ? AND status = 'approved'", (identity,)).fetchone()
        return row["role"] if row else None

    def issue_ticket(self, identity: str) -> str:
        if not self.approved(identity):
            raise PermissionError
        ticket = "game." + secrets.token_urlsafe(32)
        now = int(time.time())
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM game_tickets WHERE expires <= ?", (now,))
            db.execute("INSERT INTO game_tickets VALUES (?, ?, ?)",
                       (hashlib.sha256(ticket.encode()).hexdigest(), identity, now + 180))
        return ticket

    def consume_ticket(self, ticket: str) -> str | None:
        if not ticket.startswith("game.") or len(ticket) != 48:
            return None
        with closing(self.connect()) as db, db:
            row = db.execute("DELETE FROM game_tickets WHERE digest = ? AND expires > ? RETURNING discord_id",
                             (hashlib.sha256(ticket.encode()).hexdigest(), int(time.time()))).fetchone()
        return row["discord_id"] if row is not None and self.approved(row["discord_id"]) else None

    def ticket_account(self, token, store):
        identity = self.consume_ticket(token)
        return store.account_for_discord(identity) if identity else None

    def connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    def identify(self, account: dict, discord_user: dict | None = None, *, device: str | None = None) -> dict:
        identity = str(account["discord_id"])
        status, role = ("approved", "owner") if identity == self.owner else ("pending", "member")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if device is not None:
                if len(device) != 64 or any(c not in "0123456789abcdef" for c in device):
                    raise PermissionError
                db.execute("INSERT OR IGNORE INTO launcher_devices VALUES (?, ?)", (identity, device))
                if not db.execute("SELECT 1 FROM launcher_devices WHERE discord_id=? AND device=?",
                                  (identity, device)).fetchone():
                    raise PermissionError
            elif not db.execute("SELECT 1 FROM admission WHERE discord_id=?", (identity,)).fetchone():
                raise LookupError
            if discord_user is not None:
                db.execute("""INSERT INTO discord_profiles VALUES (?, ?)
                    ON CONFLICT(discord_id) DO UPDATE SET avatar = excluded.avatar""",
                    (identity, discord_user.get("avatar")))
            db.execute("""INSERT INTO admission VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(discord_id) DO UPDATE SET discord_name = excluded.discord_name""",
                (identity, account["name"], int(time.time()), status, role))
            result = dict(db.execute("SELECT * FROM admission WHERE discord_id = ?", (identity,)).fetchone())
            profile = db.execute("SELECT avatar FROM discord_profiles WHERE discord_id = ?", (identity,)).fetchone()
            result["avatar"] = profile["avatar"] if profile else None
            if identity == self.owner:
                result.update(status="approved", role="owner")
            return result

    def manage(self, actor: dict, target: str | None = None, action: str = "", *, accounts_path: str | None = None):
        identity = str(actor["discord_id"])
        with closing(self.connect()) as db, db:
            if action == "remove_request":
                if not accounts_path:
                    raise ValueError("Session store is required")
                db.execute("ATTACH DATABASE ? AS auth", (accounts_path,))
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status, role FROM admission WHERE discord_id = ?", (identity,)).fetchone()
            owner = identity == self.owner
            if not owner and (row is None or tuple(row) != ("approved", "admin")):
                raise PermissionError
            if target is None:
                return [dict(item) for item in db.execute("SELECT * FROM admission ORDER BY requested_at, discord_id")]
            if target == self.owner or target == identity:
                raise PermissionError
            player = db.execute("SELECT status, role FROM admission WHERE discord_id = ?", (target,)).fetchone()
            if player is None:
                raise LookupError
            if player["role"] != "member" and not owner:
                raise PermissionError
            if action == "remove_request":
                if tuple(player) != ("pending", "member"):
                    raise PermissionError
                db.execute("DELETE FROM auth.sessions WHERE account_id IN "
                           "(SELECT id FROM auth.accounts WHERE discord_id=?)", (target,))
                db.execute("DELETE FROM game_tickets WHERE discord_id=?", (target,))
                db.execute("DELETE FROM launcher_devices WHERE discord_id=?", (target,))
                db.execute("DELETE FROM discord_profiles WHERE discord_id=?", (target,))
                db.execute("DELETE FROM admission WHERE discord_id=?", (target,))
                return {"removed": True}
            statuses = {"approve": "approved", "reject": "rejected", "ban": "banned", "reopen": "pending"}
            if action in statuses:
                status, role = statuses[action], "member"
            elif action in ("promote", "demote"):
                if not owner or player["status"] != "approved":
                    raise PermissionError
                status, role = "approved", "admin" if action == "promote" else "member"
            else:
                raise ValueError("Unknown admission action")
            db.execute("UPDATE admission SET status = ?, role = ? WHERE discord_id = ?", (status, role, target))
            return dict(db.execute("SELECT * FROM admission WHERE discord_id = ?", (target,)).fetchone())

class RegionalAccess:
    """Consult the central admission service. Positive roles expire after five seconds."""

    def __init__(self, url, key):
        from urllib.parse import urlsplit
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or len(key) < 32:
            raise ValueError("Regional admission requires an HTTPS authority and a shared server key")
        self.url = url.rstrip("/") + "/api/access/region"
        self.key = key
        self.roles = {}

    def request(self, **fields):
        import json
        import urllib.request
        from urllib.parse import urlencode
        req = urllib.request.Request(self.url, data=urlencode(fields).encode(),
                                     headers={"Authorization": "Bearer " + self.key})
        try:
            with urllib.request.urlopen(req, timeout=3) as response:
                return json.load(response)
        except (OSError, ValueError):
            return {}

    def ticket_account(self, token, store):
        if len(token) != 48 or not token.startswith("game."):
            return None
        profile = self.request(ticket=token)
        if not profile.get("discord_id"):
            return None
        return store.regional_account(profile["discord_id"], profile["name"])

    def role(self, identity):
        now = time.monotonic()
        role, until = self.roles.get(identity, (None, 0))
        if now >= until:
            role = self.request(identity=identity).get("role")
            self.roles[identity] = (role, now + 5)
        return role

    def approved(self, identity):
        return self.role(identity) is not None
