"""`localhost` is two addresses, 127.0.0.1 and ::1, and a browser may use either. A board on only one of them leaves the other to any
user of the computer, whose program would then get the sign-in of an open page while the board runs."""
import contextlib
import http.client
import io
import socket
import threading
import time
import unittest
from unittest import mock

from helpers import TempDbCase
from ftask import server


def has_ipv6():
    try:
        with socket.socket(socket.AF_INET6) as s:
            s.bind(("::1", 0))
        return True
    except OSError:
        return False


def free_port():
    with socket.socket() as p:
        p.bind(("127.0.0.1", 0))
        return p.getsockname()[1]


@unittest.skipUnless(has_ipv6(), "this computer has no ::1")
class BothSidesTests(TempDbCase):
    def start(self, host):
        port, made, real = free_port(), [], server.make_server

        def remember(*a, **kw):
            made.append(real(*a, **kw))
            made[-1].quiet = True
            return made[-1]
        patch = mock.patch.object(server, "make_server", remember)
        patch.start()
        self.addCleanup(patch.stop)
        t = threading.Thread(target=server.serve, args=(self.db, host, port), daemon=True)
        t.start()
        self.addCleanup(lambda: (made[0].shutdown(), t.join(20)))
        self.until(lambda: self.get("::1", port) and self.get("127.0.0.1", port))
        return port, made[0], t

    def until(self, f):
        end = time.time() + 20
        while not f():
            self.assertLess(time.time(), end, "not in time")
            time.sleep(0.05)

    def get(self, addr, port, path="/api/version", **headers):
        c = http.client.HTTPConnection(addr, port, timeout=20)
        try:
            c.request("GET", path, headers={"Host": f"localhost:{port}", **headers})
            return c.getresponse().status
        except ConnectionRefusedError:
            return None
        finally:
            c.close()

    def test_nobody_else_can_take_the_other_address_while_the_board_runs(self):
        for host in ("127.0.0.1", "0.0.0.0", "::1"):
            with self.subTest(host), contextlib.redirect_stderr(io.StringIO()):
                port, srv, t = self.start(host)
                token = srv.app.sessions.create()
                for addr, family in (("127.0.0.1", socket.AF_INET), ("::1", socket.AF_INET6)):
                    self.assertEqual(self.get(addr, port, "/api/tasks", **{"X-Ftask-Session": token}), 200)     # one board, one sign-in
                    self.assertEqual(self.get(addr, port, "/api/tasks"), 401)
                    with socket.socket(family) as x, self.assertRaises(OSError):
                        x.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                        x.bind((addr, port))
                        x.listen()
                srv.shutdown()
                t.join(20)
                self.assertFalse(t.is_alive())
                self.assertIsNone(self.get("::1", port))                                                        # both let go: a restart works
                self.assertIsNone(self.get("127.0.0.1", port))

    def test_the_board_does_not_start_beside_a_program_on_the_other_address(self):
        with socket.socket(socket.AF_INET6) as x:
            x.bind(("::1", 0))
            x.listen()
            port, err, code = x.getsockname()[1], io.StringIO(), []
            with contextlib.redirect_stderr(err):
                t = threading.Thread(target=lambda: code.append(server.serve(self.db, "127.0.0.1", port)), daemon=True)
                t.start()
                t.join(10)
        self.assertEqual(code, [1])                                     # it said no and stopped
        self.assertIn("another program", err.getvalue())
        self.assertNotIn("Open http://localhost", err.getvalue())       # that would be the other program
        self.assertIsNone(self.get("127.0.0.1", port))                  # and nothing of ours is left listening

    def test_wrong_passphrases_on_both_addresses_are_one_count(self):
        port, srv, _ = self.start("127.0.0.1")
        seen = []
        with mock.patch.object(server.auth, "configured", return_value=True), \
                mock.patch.object(srv.app.sessions, "begin_attempt", side_effect=lambda a="": seen.append(a)):
            for addr in ("127.0.0.1", "::1"):
                c = http.client.HTTPConnection(addr, port, timeout=20)
                c.request("POST", "/api/login", '{"passphrase": "x"}', {"Host": f"localhost:{port}", "Content-Type": "application/json",
                                                                       "X-CSRF-Token": srv.app.token})
                self.assertEqual(c.getresponse().status, 429)
                c.close()
        self.assertEqual(seen, ["127.0.0.1"] * 2)


class NoIpv6Tests(TempDbCase):
    def test_a_computer_without_the_other_address_still_serves(self):
        srv = server.make_server(self.db, "127.0.0.1", 0)
        self.addCleanup(srv.server_close)
        with mock.patch.object(server, "Server6", side_effect=OSError(server.errno.EADDRNOTAVAIL, "no such address")):
            self.assertIsNone(server.other_side(srv, "127.0.0.1"))
        self.assertIsNone(server.other_side(srv, "192.0.2.7"))          # not on localhost: nothing to guard

    @unittest.skipUnless(has_ipv6(), "this computer has no ::1")
    def test_every_address_means_both_kinds(self):
        srv = server.make_server(self.db, "::", 0)
        self.addCleanup(srv.server_close)
        for addr in ("127.0.0.1", "::1"):
            socket.create_connection((addr, srv.server_address[1]), timeout=5).close()


if __name__ == "__main__":
    unittest.main()
