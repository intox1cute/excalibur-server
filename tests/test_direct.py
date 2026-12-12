import socket
import time
import unittest
from types import SimpleNamespace

from bh_server import lobby, relay
from bh_server.bits import BitReader, BitWriter
from bh_server.rooms import Rooms, Member


class DirectOnly(unittest.TestCase):
    def setUp(self):
        self.rooms = Rooms()
        self.boxes = {1: [], 2: []}
        self.room = self.rooms.create(Member(1, "a", self.boxes[1].append))
        self.rooms.join(self.room.number, Member(2, "b", self.boxes[2].append))
        self.room.started = True
        self.cfg = dict(game_host="127.0.0.1", game_port=0, turn="cloudflare", relay="native")
        self.service = relay.Discovery(self.cfg, self.rooms, self.rooms.tokens, print)
        self.cfg["game_port"] = self.service.port
        self.addCleanup(self.service.close)

    def hello(self, pid, ip, port):
        session = SimpleNamespace(player=None, player_id=pid, peer_ip=ip, cfg=self.cfg, log=lambda msg: None)
        handler = lobby.Lobby(session, self.rooms)
        handler.handle(lobby._packet(lobby.P2P_HELLO, BitWriter().uint(port).uint(1).string(ip)))
        handler.handle(lobby._packet(lobby.TURN_ADDRESS, BitWriter()))
        self.assertTrue(all(p.type == lobby.P2P_PEERS for p in self.boxes[pid]))

    def endpoint(self, pid):
        r = BitReader(self.boxes[pid][-1].payload)
        self.assertEqual(r.uint(), self.service.port)
        hi, lo = r.uint(), r.uint()
        self.assertEqual((r.uint(), r.uint()), (1, 3 - pid))
        port = r.uint()
        self.assertEqual(r.uint(), 1)
        ip = r.string()
        self.assertEqual(r.uint(), lobby.P2P_ASK_MARK)
        return relay.HEADER.pack(relay.MAGIC, relay.REGISTER, hi, lo), (ip, port)

    def test_port_mapping(self):
        self.hello(1, "192.0.2.1", 4123)
        self.hello(2, "192.0.2.2", 4321)
        data, _ = self.endpoint(1)
        for _ in range(2):
            relay.handle(data, ("192.0.2.1", 5123), self.rooms.tokens, self.rooms,
                         self.service.port, self.service.limiter)
        self.assertEqual(self.endpoint(2)[1], ("192.0.2.1", 5123))
        self.assertEqual(len(self.boxes[2]), 2)

    def test_keep_both_ports_and_legacy_compatibility(self):
        self.hello(1, "192.0.2.1", 4123)
        self.hello(2, "192.0.2.2", 4321 | lobby.MULTI_PORT)
        data, _ = self.endpoint(1)
        relay.handle(data, ("192.0.2.1", 5123), self.rooms.tokens, self.rooms,
                     self.service.port, self.service.limiter)
        r = BitReader(self.boxes[2][-1].payload)
        for _ in range(3):
            r.uint()
        self.assertEqual(r.uint(), 2)
        for port in (5123, 4123):
            self.assertEqual((r.uint(), r.uint(), r.uint(), r.string()), (1, port, 1, "192.0.2.1"))
        self.assertEqual(r.uint(), lobby.P2P_ASK_MARK)
        self.assertEqual(self.endpoint(1)[1], ("192.0.2.2", 4321))

    def test_unannounced_ip_not_disclosed(self):
        self.hello(1, "192.0.2.1", 4123)
        self.hello(2, "192.0.2.2", 4321 | lobby.MULTI_PORT)
        data, _ = self.endpoint(1)
        relay.handle(data, ("192.0.2.3", 5123), self.rooms.tokens, self.rooms,
                     self.service.port, self.service.limiter)
        lobby.announce_peers(self.rooms, self.room, self.service.port)
        self.assertEqual(self.endpoint(2)[1], ("192.0.2.1", 4123))

    def test_direct_only(self):
        dst = ("127.0.0.1", self.service.port)
        self.service.start()
        with socket.socket(type=socket.SOCK_DGRAM) as a, socket.socket(type=socket.SOCK_DGRAM) as b:
            for pid, sock in enumerate((a, b), 1):
                sock.bind(("127.0.0.1", 0))
                sock.settimeout(0.35)
                self.hello(pid, *sock.getsockname())
            da, to_b = self.endpoint(1)
            db, to_a = self.endpoint(2)
            a.sendto(da, dst)
            b.sendto(db, dst)
            for _ in range(100):
                if self.rooms.tokens.address_of(self.room, 2):
                    break
                time.sleep(.01)
            self.assertEqual(self.rooms.tokens.address_of(self.room, 2), to_b)
            a.sendto(da[:2] + bytes([0x10]) + da[3:] + (2).to_bytes(4, "big") + b"input", dst)
            with self.assertRaises(socket.timeout):
                b.recv(128)
            a.sendto(b"direct-a", to_b)
            self.assertEqual(b.recvfrom(128), (b"direct-a", to_a))
            b.sendto(b"direct-b", to_a)
            self.assertEqual(a.recvfrom(128), (b"direct-b", to_b))
