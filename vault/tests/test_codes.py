"""One-time codes: the asking process waits on its own socket, the board's Logins page lists and answers. Memory only, single use."""
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers
from helpers import eventually
from ftask import store as st
from ftask_vault import boardpage, boardtasks, codereq
from ftask_vault import logins as lg


class CodeCase(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        env = mock.patch.dict(os.environ, {codereq.ENV_DIR: str(self.tmp / "codes"), "FTASK_DB": str(self.tmp / "tasks.db"),
                                           lg.ENV_DIR: str(self.tmp / "store")})
        env.start()
        self.addCleanup(env.stop)

    def asker(self, name="bank-portal", timeout=20):
        got = {}

        def run():
            try:
                got["code"] = codereq.ask(name, timeout)
            except Exception as e:
                got["error"] = e
        th = threading.Thread(target=run, daemon=True)
        th.start()
        return got, th

    def waiting(self, n=1):
        return eventually(lambda: (lambda p: p if len(p) == n else None)(codereq.pending()))


class AskTests(CodeCase):
    def test_the_code_reaches_the_one_that_asked_and_the_request_is_gone(self):
        got, th = self.asker()
        (r,) = self.waiting()
        self.assertEqual(r["name"], "bank-portal")
        self.assertIn(f"pid {os.getpid()}", r["who"])
        codereq.answer(r["name"], r["id"], " 123 456 ")
        th.join(5)
        self.assertEqual(got, {"code": "123456"})
        self.assertEqual((codereq.pending(), os.listdir(self.tmp / "codes")), ([], []))
        with self.assertRaises(codereq.CodeError):
            codereq.answer(r["name"], r["id"], "123456")

    def test_a_code_typed_for_an_earlier_request_does_not_reach_a_later_one(self):
        got, th = self.asker()
        (r,) = self.waiting()
        with self.assertRaises(codereq.CodeError) as cm:
            codereq.answer(r["name"], "an-older-id", "654321")
        self.assertNotIn("654321", str(cm.exception))
        self.assertEqual(got, {})
        codereq.answer(r["name"], r["id"], "111222")
        th.join(5)
        self.assertEqual(got["code"], "111222")

    def test_bad_codes_and_names_are_refused_and_the_request_keeps_waiting(self):
        got, th = self.asker()
        (r,) = self.waiting()
        for bad in ("", "12", "12ab56", "1" * 11, None, 123456, "１２３４５６"):
            with self.assertRaises(codereq.CodeError):
                codereq.answer(r["name"], r["id"], bad)
        for name in ("../x", "a/b", None, ""):
            with self.assertRaises(codereq.CodeError):
                codereq.answer(name, r["id"], "123456")
        self.assertEqual(len(codereq.pending()), 1)
        codereq.answer(r["name"], r["id"], "123456")
        th.join(5)

    def test_it_expires(self):
        with mock.patch.object(codereq, "MAX_WAIT", 1):
            got, th = self.asker(timeout=1)
            th.join(5)
        self.assertIsInstance(got["error"], codereq.Expired)
        self.assertEqual(os.listdir(self.tmp / "codes"), [])

    @helpers.linux_only
    def test_one_request_per_login_and_a_dead_one_is_replaced(self):
        got, th = self.asker()
        (r,) = self.waiting()
        with self.assertRaises(codereq.CodeError):
            codereq.ask("bank-portal", 10)
        codereq.answer(r["name"], r["id"], "123456")
        th.join(5)
        s = socket.socket(socket.AF_UNIX)       # what a killed process leaves behind
        s.bind(str(self.tmp / "codes" / "bank-portal.sock"))
        s.close()
        got, th = self.asker()
        (r,) = self.waiting()
        codereq.answer(r["name"], r["id"], "777888")
        th.join(5)
        self.assertEqual(got["code"], "777888")

    @helpers.linux_only
    def test_another_users_process_gets_nothing_and_cannot_answer(self):
        got, th = self.asker()
        (r,) = self.waiting()
        with mock.patch.object(codereq, "_peer", return_value=(1, os.getuid() + 1)):
            self.assertEqual(codereq.pending(), [])
            with self.assertRaises(codereq.CodeError):
                codereq.answer(r["name"], r["id"], "123456")
        self.assertEqual(got, {})
        codereq.answer(r["name"], r["id"], "123456")
        th.join(5)

    def test_a_folder_others_can_open_or_a_link_is_refused(self):
        d = self.tmp / "codes"
        d.mkdir(mode=0o755)
        with self.assertRaises(codereq.CodeError):
            codereq.ask("x", 10)
        d.rmdir()
        (self.tmp / "real").mkdir(mode=0o700)
        d.symlink_to(self.tmp / "real")
        with self.assertRaises(codereq.CodeError):
            codereq.ask("x", 10)
        self.assertEqual(codereq.pending(), [])

    @helpers.linux_only
    def test_a_silent_connection_does_not_stop_the_code(self):
        with mock.patch.object(codereq, "PEER_WAIT", 0.3):
            got, th = self.asker()
            (r,) = self.waiting()
            s = socket.socket(socket.AF_UNIX)
            s.connect(str(self.tmp / "codes" / "bank-portal.sock"))
            time.sleep(0.5)
            codereq.answer(r["name"], r["id"], "123456")
            th.join(5)
            s.close()
        self.assertEqual(got["code"], "123456")


@helpers.linux_only   # test_loopback_codes.py has the same for the Windows channel
class EarlyCloseTests(CodeCase):
    def test_an_agent_that_hangs_up_before_our_line_is_an_answer_too(self):
        """It says nothing before it has read the line, so there is no reason to lose: the board says that nobody waits any more."""
        srv = codereq._bind(codereq.folder(create=True) / "bank-portal.sock")
        self.addCleanup(srv.close)

        def hang_up():
            for _ in range(20):
                srv.accept()[0].close()
        t = threading.Thread(target=hang_up, daemon=True)
        t.start()
        for _ in range(20):
            with self.assertRaisesRegex(codereq.CodeError, "no longer waiting"):
                codereq.answer("bank-portal", "x", "123456")
        t.join(5)


@helpers.linux_only   # test_loopback_codes.py has the same for the Windows channel
class BusyAgentTests(CodeCase):
    def idle(self, n):
        for _ in range(n):   # connections that say nothing: each holds the agent for PEER_WAIT
            s = socket.socket(socket.AF_UNIX)
            s.connect(str(codereq.folder() / "bank-portal.sock"))
            self.addCleanup(s.close)

    def test_a_code_that_the_agent_takes_late_is_not_called_lost(self):
        got, th = self.asker()
        rid = self.waiting()[0]["id"]
        self.idle(2)
        codereq.answer("bank-portal", rid, "123456")
        th.join(5)
        self.assertEqual(got, {"code": "123456"})

    def test_no_answer_in_time_is_said_as_it_is(self):
        got, th = self.asker()
        rid = self.waiting()[0]["id"]
        self.idle(1)
        with mock.patch.object(codereq, "ANSWER_WAIT", 0.3), self.assertRaisesRegex(codereq.CodeError, "not certain"):
            codereq.answer("bank-portal", rid, "123456")
        th.join(5)
        self.assertEqual(got, {"code": "123456"})   # and here it did arrive


class WhoTests(unittest.TestCase):
    def test_the_card_never_shows_an_argument(self):
        py = "/usr/bin/python3.12"
        for exe, argv, want in ((py, ["/usr/bin/python3", "/x/bin/ftask-vault", "code", "shop"], "ftask-vault code"), ("/usr/bin/curl", ["curl", "-H", "Bearer sk-1"], "curl"),
                                (py, ["python3", "-c", "key='sk-1'"], "python"), ("/usr/bin/bash", ["bash", "-c", "x sk-1"], "bash"),
                                ("/usr/bin/curl", ["curl", "https://h/p?token=sk-1"], "curl"), (py, ["python3", "job.py", "sk-1"], "job.py"),
                                (py, ["python", "/x/ftask-vault", "x=sk-1"], "ftask-vault"), (py, ["python", "/x/python-tool", "sk-1"], "python"),
                                ("/opt/python-tool", ["python-tool", "sk-1", "x"], "python-tool"), ("/usr/bin/mysql (deleted)", ["mysql: -psk-1"], "mysql"),
                                (py, ["worker: sk-1"], "python"), (py, ["worker", "sk-1.py"], "python")):
            with mock.patch.object(codereq.Path, "read_bytes", return_value=b"\0".join(a.encode() for a in argv) + b"\0"), \
                    mock.patch.object(codereq.os, "readlink", return_value=exe):
                self.assertEqual(codereq.who(7), "pid 7: " + want)


class BoardPageTests(CodeCase):
    def test_the_page_lists_a_waiting_request_and_hands_the_code_over(self):
        got, th = self.asker()
        (r,) = self.waiting()
        status, page = boardpage.board_page("", {})
        self.assertEqual(status, 200)
        self.assertIn("Code needed: bank-portal", page)
        self.assertIn('name="_ftoken" value="__FTASK_FORM_TOKEN__"', page)
        self.assertEqual(boardpage.board_post("/code", {"name": [r["name"]], "id": [r["id"]], "code": ["12"]})[0], 409)
        self.assertEqual(boardpage.board_post("/code", {"name": [r["name"]], "id": [r["id"]], "code": ["123456"]}), (303, "/x/vault/?sent=1"))
        th.join(5)
        self.assertEqual(got["code"], "123456")
        self.assertNotIn("Code needed", boardpage.board_page("", {"sent": ["1"]})[1])
        self.assertNotIn(b"123456", b"".join(f.read_bytes() for f in self.tmp.rglob("*") if f.is_file()))

    def test_the_page_does_not_say_not_sent_when_that_is_not_certain(self):
        one = {"name": ["bank-portal"], "id": ["x"], "code": ["123456"]}
        with mock.patch.object(codereq, "_request", side_effect=codereq.Late("bad request")), mock.patch.object(codereq, "folder", return_value=self.tmp):
            status, page = boardpage.board_post("/code", one)
        self.assertEqual(status, 409)
        self.assertIn("it is not certain that the agent has the code", page)
        self.assertNotIn("Not sent", page)
        with mock.patch.object(codereq, "_request", return_value=None), mock.patch.object(codereq, "folder", return_value=self.tmp):
            self.assertIn("Not sent: the agent is no longer waiting", boardpage.board_post("/code", one)[1])

    def test_no_password_is_shown_and_what_agents_wrote_is_escaped(self):
        with mock.patch.object(lg, "_unseal", side_effect=AssertionError("the board must not open the chip")):
            lg.save("shop", url="https://shop.example.com/", username="<b>bob</b>@example.com", password="pw-MARKER-1!", note="<script>x</script>")
            page = boardpage.board_page("", {})[1]
        self.assertIn("&lt;b&gt;bob&lt;/b&gt;", page)
        self.assertNotIn("<script>", page)
        self.assertNotIn("pw-MARKER-1!", page)
        self.assertIn("not encrypted yet", page)

    def test_unknown_places_are_404(self):
        self.assertEqual((boardpage.board_page("/x", {})[0], boardpage.board_post("", {})[0]), (404, 404))

    def test_switching_the_page_on_and_off_keeps_other_plugins(self):
        f = self.tmp / "plugins.json"
        other = {"mount": "calls", "label": "Calls", "module": "my_calls"}
        f.write_text(json.dumps([other]))
        with mock.patch.dict(os.environ, {"FTASK_PLUGINS_FILE": str(f)}):
            boardpage.switch(True)
            boardpage.switch(True)
            items = json.loads(f.read_text())
            self.assertEqual([p["mount"] for p in items], ["calls", "vault"])
            from ftask.plugins import Plugins
            p = Plugins()
            self.assertEqual(p.errors, [])
            self.assertEqual(p.page("vault", "", {})[0], 200)
            boardpage.switch(False)
            self.assertEqual(json.loads(f.read_text()), [other])
            f.write_text("{broken")
            with self.assertRaises(lg.LoginError):
                boardpage.switch(True)
            self.assertEqual(f.read_text(), "{broken")


class BoardTaskTests(CodeCase):
    def test_code_needed_opens_a_task_and_closes_it_afterwards(self):
        self.assertTrue(boardtasks.code_needed("shop", 180))
        s = st.Store(str(self.tmp / "tasks.db"))
        self.assertEqual((s.get("vault/code/shop")["status"], s.get("vault/code/shop")["title"]), ("open", "Code needed: shop"))
        try:
            link = st.normalize_link("/x/vault")
        except st.ValidationError:                          # an ftask up to 0.5.2: the task comes all the same, with the words only
            link = None
        self.assertEqual(s.get("vault/code/shop")["steps"][0].get("link"), link)
        boardtasks.code_done("shop")
        self.assertEqual(s.get("vault/code/shop")["status"], "done")
        boardtasks.code_needed("shop", 180)
        self.assertEqual(s.get("vault/code/shop")["status"], "open")

    @helpers.linux_only
    def test_a_board_that_cannot_be_written_stops_nothing(self):
        with mock.patch.dict(os.environ, {"FTASK_DB": "/proc/nowhere/tasks.db"}):
            self.assertFalse(boardtasks.exec_alarm("a/key", 21, 10))
            boardtasks.code_done("shop")


if __name__ == "__main__":
    unittest.main()
