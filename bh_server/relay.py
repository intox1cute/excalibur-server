from __future__ import annotations

import secrets
import socket
import struct
import threading
import time

MAGIC = 0xBF02
REGISTER = 0x11
HEADER = struct.Struct(">HBII")

MAX_RATE = 400
MAX_BYTES = 160_000


class Limiter:

    def __init__(self, max_rate: int = MAX_RATE, max_bytes: int = MAX_BYTES, log=None, clock=None) -> None:
        self.max_rate, self.max_bytes, self.log = int(max_rate), int(max_bytes), log
        self.clock = clock or time.monotonic
        self._win: dict[int, list] = {}
        self._swept = self.clock()
        self._lock = threading.Lock()
        self.dropped = 0

    def allow(self, token: int, size: int) -> bool:
        now = self.clock()
        with self._lock:
            w = self._win.get(token)
            if w is None or now - w[0] >= 1.0:
                if w is None:
                    w = self._win[token] = [now, 0, 0, False]
                else:
                    w[0], w[1], w[2] = now, 0, 0
            w[1] += 1
            w[2] += size
            if w[1] <= self.max_rate and w[2] <= self.max_bytes:
                ok = True
            else:
                ok = False
                self.dropped += 1
                first = not w[3]
                w[3] = True
            if now - self._swept >= 60.0:
                self._swept = now
                for t in [t for t, v in self._win.items() if now - v[0] >= 60.0]:
                    del self._win[t]
        if not ok and first and self.log is not None:
            self.log(f"UDP discovery: client over the cap ({self.max_rate} datagrams / {self.max_bytes} bytes a "
                     f"second): dropping its excess")
        return ok


def limiter_for(cfg: dict, log=None) -> Limiter:
    return Limiter(int(cfg.get("relay_max_rate") or MAX_RATE), int(cfg.get("relay_max_bytes") or MAX_BYTES), log)


class Tokens:

    def __init__(self) -> None:
        self._by_token: dict[int, tuple[object, int]] = {}
        self._token_of: dict[tuple[int, int], int] = {}
        self._addr: dict[int, tuple[str, int]] = {}
        self._lock = threading.Lock()

    def issue(self, room, player_id: int) -> int:
        with self._lock:
            key = (id(room), player_id)
            token = self._token_of.get(key)
            if token is None:
                token = secrets.randbits(64) or 1
                self._token_of[key] = token
                self._by_token[token] = (room, player_id)
        return token

    def forget_player(self, room, player_id: int) -> None:
        with self._lock:
            token = self._token_of.pop((id(room), player_id), None)
            if token is None:
                return
            self._by_token.pop(token, None)
            self._addr.pop(token, None)

    def register(self, token: int, addr: tuple[str, int]):
        with self._lock:
            who = self._by_token.get(token)
            if who is None or self._addr.get(token) == addr:
                return None
            self._addr[token] = addr
            return who

    def address_of(self, room, player_id: int) -> tuple[str, int] | None:
        with self._lock:
            token = self._token_of.get((id(room), player_id))
            return self._addr.get(token) if token is not None else None

    def forget_room(self, room) -> None:
        with self._lock:
            for key in [k for k in self._token_of if k[0] == id(room)]:
                token = self._token_of.pop(key)
                self._by_token.pop(token, None)
                self._addr.pop(token, None)


def split(data: bytes) -> tuple[int, int] | None:
    if len(data) < HEADER.size:
        return None
    magic, kind, hi, lo = HEADER.unpack_from(data)
    return (kind, (hi << 32) | lo) if magic == MAGIC else None


def handle(data: bytes, addr: tuple[str, int], tokens: Tokens, rooms, port: int, limiter: Limiter, log=None) -> None:
    # No forwarding callback or payloads. Only the fixed-length UDP registration is accepted.
    if len(data) != HEADER.size:
        return
    head = split(data)
    if head is None or head[0] != REGISTER or not addr[1]:
        return
    who = tokens.register(head[1], addr)
    if who is None or not limiter.allow(head[1], len(data)):
        return
    room, sender = who
    with rooms.lock:
        info = room.p2p.get(sender)
        if not info:
            return
        known = addr[0] in info["addresses"]
        remapped = addr[1] != info["port"]
    if log:
        log(f"UDP discovery room {room.number} player {sender}: announced_ip={known}, remapped={remapped}")
    if not known or not remapped:
        return
    from .lobby import announce_peers
    announce_peers(rooms, room, port)


class Discovery:

    def __init__(self, cfg: dict, rooms, tokens: Tokens, log) -> None:
        self.rooms, self.tokens, self.log = rooms, tokens, log
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((cfg["game_host"], cfg["game_port"]))
        try:
            self.sock.ioctl(socket.SIO_UDP_CONNRESET, False)
        except (AttributeError, OSError, ValueError):
            pass
        for opt in (socket.SO_RCVBUF, socket.SO_SNDBUF):
            try:
                self.sock.setsockopt(socket.SOL_SOCKET, opt, 1 << 20)
            except OSError:
                pass
        self.port = self.sock.getsockname()[1]
        self.limiter = limiter_for(cfg, log)

    def serve_forever(self) -> None:
        while True:
            try:
                data, addr = self.sock.recvfrom(2048)
            except ConnectionResetError:
                continue
            except OSError:
                return
            try:
                handle(data, addr, self.tokens, self.rooms, self.port, self.limiter, self.log)
            except OSError:
                pass

    def start(self) -> threading.Thread:
        t = threading.Thread(target=self.serve_forever, daemon=True)
        t.start()
        return t

    def close(self) -> None:
        self.sock.close()
