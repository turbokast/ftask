"""The code card's channel on Windows: a loopback port and a key file. Runs on Linux too, where the Unix socket is the normal way."""
import json
import os
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import helpers
from ftask_vault import codereq

CODE = "482913"


class LoopbackCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / "codes"
        for p in (mock.patch.dict(os.environ, {"FTASK_VAULT_CODES": str(self.dir)}), mock.patch.object(codereq, "LOOPBACK", True)):
            p.start()
            self.addCleanup(p.stop)

    def asking(self, name="shop", timeout=20):
        box = {}

        def go():
            try:
                box["code"] = codereq.ask(name, timeout)
            except codereq.CodeError as e:
                box["error"] = e
        t = threading.Thread(target=go, daemon=True)
        t.start()
        helpers.eventually(codereq.pending)
        return t, box

    def impostor(self, path, talk):
        """Something else that listens on the port named in `path`; returns what it was sent."""
        srv = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(srv.close)
        rec = {"port": srv.getsockname()[1], "key": "11" * 32, "pid": 1, "who": "x"}
        fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
        os.write(fd, json.dumps(rec).encode())
        os.close(fd)
        got = []

        def go():
            conn, _ = srv.accept()
            conn.settimeout(3)
            with conn:
                try:
                    got.append(conn.recv(4096))
                    conn.sendall(talk)
                    got.append(conn.recv(4096))
                except OSError:
                    pass
        t = threading.Thread(target=go, daemon=True)
        t.start()
        return t, got

    def test_a_code_reaches_the_agent_once(self):
        t, box = self.asking()
        p = codereq.pending()[0]
        self.assertEqual((p["name"], p["who"]), ("shop", f"pid {os.getpid()}: ftask-vault code"))
        with self.assertRaises(codereq.CodeError):
            codereq.answer("shop", "another-id", CODE)
        with self.assertRaises(codereq.CodeError):
            codereq.answer("shop", p["id"], "12")
        codereq.answer("shop", p["id"], "482 913")
        t.join(5)
        self.assertEqual(box, {"code": CODE})
        self.assertEqual((codereq.pending(), os.listdir(self.dir)), ([], []))
        with self.assertRaises(codereq.CodeError):
            codereq.answer("shop", p["id"], CODE)

    def test_a_second_request_for_the_same_login_is_refused(self):
        t, box = self.asking()
        with self.assertRaisesRegex(codereq.CodeError, "already being asked"):
            codereq.ask("shop", 10)
        codereq.answer("shop", codereq.pending()[0]["id"], CODE)
        t.join(5)
        self.assertEqual(box["code"], CODE)

    def test_a_program_without_the_key_learns_and_changes_nothing(self):
        t, box = self.asking()
        port = json.loads((self.dir / "shop.port").read_text())["port"]
        rid = codereq.pending()[0]["id"]
        for lines in ([{"op": "info"}], [{"hello": "a"}, {"op": "info"}], [{"hello": "a"}, {"op": "code", "id": rid, "code": "000000", "proof": "0" * 64}]):
            with socket.create_connection(("127.0.0.1", port), timeout=3) as s:
                for line in lines:
                    s.sendall(json.dumps(line).encode() + b"\n")
                    seen = b""
                    try:
                        seen = s.recv(4096)
                    except OSError:
                        pass
                    self.assertNotIn(b"expires_in", seen)
                    self.assertNotIn(rid.encode(), seen)
        codereq.answer("shop", rid, CODE)
        t.join(5)
        self.assertEqual(box["code"], CODE)

    def test_a_program_on_a_dead_requests_port_is_never_sent_the_code(self):
        codereq.folder(create=True)
        for reply in (b'{"ok": true}\n', b'{"nonce": "a", "proof": "' + b"0" * 64 + b'"}\n', b'{"nonce": 5, "proof": 5}\n', b"junk\n"):
            path = self.dir / "shop.port"
            t, got = self.impostor(path, reply)
            with self.assertRaises(codereq.CodeError):
                codereq.answer("shop", "some-id", CODE)
            t.join(5)
            self.assertTrue(got)
            self.assertNotIn(CODE.encode(), b"".join(got))
            self.assertNotIn(b"some-id", b"".join(got))
            path.unlink()

    def test_a_file_left_by_a_killed_agent_does_not_block_the_next(self):
        codereq.folder(create=True)
        s = socket.create_server(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        fd = os.open(self.dir / "shop.port", os.O_WRONLY | os.O_CREAT, 0o600)
        os.write(fd, json.dumps({"port": port, "key": "22" * 32, "pid": 1, "who": "x"}).encode())
        os.close(fd)
        self.assertEqual(codereq.pending(), [])
        t, box = self.asking()
        codereq.answer("shop", codereq.pending()[0]["id"], CODE)
        t.join(5)
        self.assertEqual(box["code"], CODE)


if __name__ == "__main__":
    unittest.main()
