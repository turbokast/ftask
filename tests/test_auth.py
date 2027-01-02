import contextlib
import http.client
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from helpers import FTASK, TempDbCase, PRIVATE, WINDOWS
from ftask import paths
from ftask import auth, server
from ftask import store as st

PASSPHRASE = "correct horse battery staple"


class AuthFileCase(TempDbCase):
    def setUp(self):
        super().setUp()
        self.auth_file = self.tmp / "cfg" / "founder-auth.json"
        auth.PATH_OVERRIDE = self.auth_file
        self.addCleanup(lambda: setattr(auth, "PATH_OVERRIDE", None))


class PassphraseStoreTests(AuthFileCase):
    def test_only_a_salted_hash_is_stored_in_a_private_file(self):
        auth.store_passphrase(PASSPHRASE)
        raw = self.auth_file.read_text()
        self.assertNotIn(PASSPHRASE, raw)
        self.assertEqual(oct(self.auth_file.stat().st_mode & 0o777), oct(PRIVATE))
        self.assertTrue(auth.verify(PASSPHRASE))
        self.assertFalse(auth.verify(PASSPHRASE + "x"))
        self.assertFalse(auth.verify(""))

    def test_short_passphrase_refused_and_nothing_written(self):
        with self.assertRaises(auth.AuthError):
            auth.store_passphrase("short")
        self.assertFalse(self.auth_file.exists())

    def test_a_passphrase_already_there_is_only_replaced_with_the_current_one(self):
        """A script that thought a changed HOME kept it apart saved a random one over the real one."""
        auth.store_passphrase(PASSPHRASE)
        before = self.auth_file.read_bytes()
        for current in (None, "", "not the passphrase"):
            with self.subTest(current=current), self.assertRaises(auth.AuthError) as e:
                auth.store_passphrase("a trial's own passphrase", current)
            self.assertIn(str(self.auth_file), str(e.exception))
            self.assertEqual(self.auth_file.read_bytes(), before)
            self.assertFalse(auth.previous_path().exists())
        auth.store_passphrase("a new passphrase 123", PASSPHRASE)
        self.assertTrue(auth.verify("a new passphrase 123"))

    def test_a_damaged_file_or_a_dead_link_is_not_replaced_either(self):
        self.auth_file.parent.mkdir(parents=True)
        self.auth_file.write_text("{not json")
        with self.assertRaises(auth.AuthError):
            auth.store_passphrase(PASSPHRASE, PASSPHRASE)
        self.assertEqual(self.auth_file.read_text(), "{not json")
        self.auth_file.unlink()
        try:
            self.auth_file.symlink_to(self.tmp / "nowhere")
        except OSError:
            self.skipTest("no links here")
        with self.assertRaises(auth.AuthError):
            auth.store_passphrase(PASSPHRASE)

    def test_the_replaced_file_is_kept_and_works_when_put_back(self):
        auth.store_passphrase(PASSPHRASE)
        auth.store_passphrase("a new passphrase 123", PASSPHRASE)
        kept = auth.previous_path()
        self.assertEqual(kept.parent, self.auth_file.parent)
        if os.name == "posix":
            self.assertEqual(oct(kept.stat().st_mode & 0o777), "0o600")
        os.replace(kept, self.auth_file)
        self.assertTrue(auth.verify(PASSPHRASE))
        self.assertFalse(auth.verify("a new passphrase 123"))

    def test_verify_is_false_without_a_file_or_with_a_damaged_one(self):
        self.assertFalse(auth.verify(PASSPHRASE))
        self.auth_file.parent.mkdir(parents=True)
        self.auth_file.write_text("{not json")
        self.assertFalse(auth.verify(PASSPHRASE))

    def test_interactive_set_needs_a_terminal(self):
        with mock.patch("sys.stdin.isatty", return_value=False):
            self.assertEqual(auth.set_passphrase_interactive(), 2)
        self.assertFalse(self.auth_file.exists())

    def test_interactive_set_and_change_ask_for_the_current_passphrase(self):
        answers = iter([PASSPHRASE, PASSPHRASE])
        with mock.patch("sys.stdin.isatty", return_value=True), mock.patch("sys.stderr.isatty", return_value=True), \
                mock.patch("getpass.getpass", side_effect=lambda *_: next(answers)):
            self.assertEqual(auth.set_passphrase_interactive(), 0)
        self.assertTrue(auth.verify(PASSPHRASE))
        with mock.patch("sys.stdin.isatty", return_value=True), mock.patch("sys.stderr.isatty", return_value=True), \
                mock.patch("getpass.getpass", side_effect=["wrong guess here", "a new passphrase 123", "a new passphrase 123"]):
            self.assertEqual(auth.set_passphrase_interactive(), 1)
        self.assertTrue(auth.verify(PASSPHRASE))
        with mock.patch("sys.stdin.isatty", return_value=True), mock.patch("sys.stderr.isatty", return_value=True), \
                mock.patch("getpass.getpass", side_effect=[PASSPHRASE, "a new passphrase 123", "a new passphrase 123"]):
            self.assertEqual(auth.set_passphrase_interactive(), 0)
        self.assertTrue(auth.verify("a new passphrase 123"))
        self.assertFalse(auth.verify(PASSPHRASE))

    def test_a_python_without_scrypt_says_so_and_asks_for_nothing(self):
        """Apple's own Python 3.9: `uv tool install ftask` takes it on a Mac with the developer tools, and the board could be signed in to by nobody."""
        said = io.StringIO()
        with mock.patch.object(auth.hashlib, "scrypt", None), mock.patch("sys.stdin.isatty", return_value=True), contextlib.redirect_stderr(said), \
                mock.patch("getpass.getpass", side_effect=AssertionError("asked")):
            said.isatty = lambda: True
            self.assertEqual(auth.set_passphrase_interactive(), 1)
            self.assertEqual(server.serve(self.db, "127.0.0.1", 0), 1)
            self.assertIn("--python 3.13 ftask", auth.no_scrypt())
        self.assertEqual(said.getvalue().count("was built without scrypt"), 2)
        self.assertFalse(self.auth_file.exists())
        self.assertEqual(auth.no_scrypt(), "")


class SessionTests(unittest.TestCase):
    def test_tokens_expire_and_can_be_revoked(self):
        now = [0.0]
        s = auth.Sessions(ttl=10, clock=lambda: now[0])
        token = s.create()
        self.assertTrue(s.valid(token))
        self.assertFalse(s.valid("") or s.valid("nope"))
        now[0] = 11
        self.assertFalse(s.valid(token))
        token = s.create()
        s.revoke(token)
        self.assertFalse(s.valid(token))

    def test_use_extends_the_session_but_idle_time_still_expires_it(self):
        now = [0.0]
        s = auth.Sessions(ttl=10, clock=lambda: now[0])
        token = s.create()
        for t in (8, 16, 24):                                 # used every 8s: still valid well past the first 10s
            now[0] = t
            self.assertTrue(s.valid(token))
        now[0] = 35                                           # 11s idle
        self.assertFalse(s.valid(token))
        now[0] = 36
        self.assertFalse(s.valid(token))                      # an expired token is not revived

    def test_attempts_are_counted_before_the_check_and_lock_until_the_window_passes(self):
        now = [0.0]
        s = auth.Sessions(max_failures=3, window=60, clock=lambda: now[0])
        self.assertEqual([s.begin_attempt() for _ in range(5)], [True, True, True, False, False])
        now[0] = 61
        self.assertTrue(s.begin_attempt())

    def test_one_address_cannot_lock_out_another(self):
        now = [0.0]
        s = auth.Sessions(max_failures=3, window=60, clock=lambda: now[0])
        self.assertEqual([s.begin_attempt("10.0.0.9") for _ in range(5)], [True, True, True, False, False])
        self.assertTrue(s.begin_attempt("127.0.0.1"))          # the human on another address still gets in

    def test_the_lock_doubles_each_time_an_address_comes_back(self):
        now = [0.0]
        s = auth.Sessions(max_failures=2, window=60, max_lock=200, clock=lambda: now[0])
        self.assertEqual([s.begin_attempt("a") for _ in range(3)], [True, True, False])   # locked 0..60
        now[0] = 61
        self.assertEqual([s.begin_attempt("a") for _ in range(3)], [True, True, False])   # locked 61..181
        now[0] = 180
        self.assertFalse(s.begin_attempt("a"))
        now[0] = 182
        self.assertEqual([s.begin_attempt("a") for _ in range(3)], [True, True, False])   # capped at 200: 182..382
        now[0] = 381
        self.assertFalse(s.begin_attempt("a"))
        now[0] = 383
        self.assertTrue(s.begin_attempt("a"))
        s.create("a")                                           # a good login forgets the address's history
        now[0] = 384
        self.assertEqual([s.begin_attempt("a") for _ in range(3)], [True, True, False])
        now[0] = 445
        self.assertTrue(s.begin_attempt("a"))                   # back to one window

    def test_many_addresses_together_hit_the_overall_ceiling(self):
        s = auth.Sessions(max_failures=5, window=60, global_failures=6)
        self.assertEqual([s.begin_attempt(f"10.0.0.{i}") for i in range(8)], [True] * 6 + [False, False])

    def test_locked_addresses_still_count_towards_the_overall_ceiling(self):
        now = [0.0]
        s = auth.Sessions(max_failures=5, window=60, global_failures=20, clock=lambda: now[0])
        let_through = sum(s.begin_attempt(f"10.0.0.{a}") for a in range(50) for _ in range(6))
        self.assertEqual(let_through, 20)
        self.assertFalse(s.begin_attempt("127.0.0.1"))
        now[0] = 61                                             # and it ends with the window
        self.assertTrue(s.begin_attempt("127.0.0.1"))

    def test_the_link_token_is_separate_and_only_for_reading(self):
        now = [0.0]
        s = auth.Sessions(ttl=10, clock=lambda: now[0])
        token = s.create()
        link = s.link_for(token)
        self.assertTrue(link and link != token)
        self.assertTrue(s.valid_link(link))
        self.assertFalse(s.valid(link))                       # never a session token
        self.assertFalse(s.valid_link(token))
        self.assertEqual(s.keys(), [s.key_for(token)])
        self.assertFalse(s.valid(s.key_for(token)) or s.valid_link(s.key_for(token)))      # the name a form token is made for opens nothing
        self.assertEqual(s.link_for(link), "")
        now[0] = 11
        self.assertFalse(s.valid_link(link))                # expires with its session
        token = s.create()
        link = s.link_for(token)
        s.revoke(token)                                         # signing out ends the link token with the session
        self.assertFalse(s.valid_link(link))

    def test_a_session_lasts_at_least_twelve_hours_without_use(self):
        now = [0.0]
        s = auth.Sessions(clock=lambda: now[0])
        token = s.create()
        now[0] = 12 * 3600 + 60
        self.assertTrue(s.valid(token))

    def kept(self, now, gen=lambda: (1, 2, 3), **kw):
        if not hasattr(self, "file"):
            d = tempfile.TemporaryDirectory()
            self.addCleanup(d.cleanup)
            self.file = auth.sessions_path(Path(d.name) / "tasks.db", 4747)
        return auth.Sessions(clock=lambda: now[0], generation=gen, path=self.file, **kw)

    def test_a_restart_signs_nobody_out_and_the_file_opens_nothing(self):
        now = [1e9]
        a = self.kept(now)
        token = a.create()
        link = a.link_for(token)
        self.assertEqual(self.file.stat().st_mode & 0o777, PRIVATE)
        text = self.file.read_text()
        self.assertNotIn(token, text)
        self.assertNotIn(link, text)
        b = self.kept(now)
        self.assertTrue(b.valid(token) and b.valid_link(link))
        self.assertEqual(b.link_for(token), link)
        for k, r in json.loads(text)["sessions"].items():
            self.assertFalse(b.valid(k) or b.valid(r["link"]) or b.valid_link(k) or b.valid_link(r["link"]))
        b.revoke(token)
        self.assertFalse(self.kept(now).valid(token))                  # signed out stays signed out

    def test_a_session_saved_by_an_older_version_goes_on_and_its_cookie_opens_nothing(self):
        import hashlib, hmac
        now = [1e9]
        token = self.kept(now).create()
        old = hmac.new(token.encode(), b"cookie", hashlib.sha256).hexdigest()      # as 0.7 made it: a program may have copied it
        d = json.loads(self.file.read_text())
        for r in d["sessions"].values():
            del r["link"]
            r["cookie"] = hashlib.sha256(old.encode()).hexdigest()
        self.file.write_text(json.dumps(d))
        s = self.kept(now)
        self.assertFalse(s.valid_link(old) or s.valid_link("") or s.known("", "") or s.known("", old))
        link = s.link_for(token)                                       # still signed in, with a link token of its own
        self.assertTrue(link and s.valid_link(link))
        self.assertTrue(self.kept(now).valid_link(link))               # which is in the file at once
        self.assertFalse(self.kept(now).valid_link(old))

    def test_a_restart_keeps_the_idle_time_and_use_reaches_the_file(self):
        now = [1e9]
        a = self.kept(now, ttl=5000)
        token = a.create()
        now[0] += 4000
        self.assertTrue(a.valid(token))
        now[0] += 4000
        self.assertTrue(self.kept(now, ttl=5000).valid(token))
        now[0] += 5001
        self.assertFalse(self.kept(now, ttl=5000).valid(token))
        token = a.create()
        now[0] -= 10 ** 6                                               # a clock put back lengthens nothing
        b = self.kept(now, ttl=5000)
        now[0] += 5001
        self.assertFalse(b.valid(token))

    def test_a_clock_put_back_while_running_lengthens_nothing(self):
        now = [1e9]
        s = self.kept(now, ttl=5000)
        token = s.create()
        now[0] -= 10 ** 6
        self.assertTrue(s.known(token))
        now[0] += 5001
        self.assertFalse(s.valid(token))

    def test_a_new_passphrase_ends_the_kept_sessions_too(self):
        now, gen = [1e9], [(1, 2, 3)]
        token = self.kept(now, lambda: gen[0]).create()
        self.assertTrue(self.kept(now, lambda: gen[0]).valid(token))
        for other in ((1, 2, 4), None):
            gen[0] = other
            self.assertFalse(self.kept(now, lambda: gen[0]).valid(token))
        gen[0] = (1, 2, 3)
        self.assertFalse(self.kept(now, lambda: gen[0]).valid(token))   # and they do not come back

    def test_a_damaged_file_or_a_full_disk_only_costs_a_sign_in(self):
        now = [1e9]
        self.kept(now)
        for text in ("", "{", "[]", '{"sessions": {"a": 1}}', '{"sessions": {"a": {"link": "b", "until": "x"}}}',
                     '{"sessions": {"a": {"link": "b", "until": ' + "9" * 400 + '}}}', "[" * 200000):
            self.file.write_text(text)
            s = self.kept(now)
            self.assertFalse(s.valid("a") or s.valid_link("b"))
        with mock.patch("tempfile.mkstemp", side_effect=OSError(28, "full")):
            token = s.create()
        self.assertTrue(s.valid(token))
        token = s.create()
        with mock.patch("tempfile.mkstemp", side_effect=OSError(28, "full")):
            s.revoke(token)
        self.assertFalse(self.kept(now).valid(token))                   # signed out, also when that could not be written

    def test_an_old_sign_in_never_takes_the_live_ones_with_it_on_a_full_disk(self):
        now, gen = [1e9], [1]
        s = self.kept(now, lambda: gen[0])
        old = s.create()
        gen[0] = 2                                                      # a new passphrase
        new = s.create()
        with mock.patch("tempfile.mkstemp", side_effect=OSError(28, "full")):
            self.assertFalse(s.known(old))
        again = self.kept(now, lambda: gen[0])                          # a restart
        self.assertTrue(again.valid(new))
        self.assertFalse(again.valid(old) or again.known(old))

    def test_a_session_that_ran_out_stays_over_when_the_clock_goes_back(self):
        now = [1e9]
        s = self.kept(now, ttl=100)
        token = s.create()
        now[0] += 101
        self.assertFalse(s.known(token))
        now[0] -= 60
        self.assertFalse(s.valid(token) or self.kept(now, ttl=100).valid(token))

    def test_a_sign_out_holds_when_the_folder_lets_nothing_be_written_or_removed(self):
        now = [1e9]
        s = self.kept(now)
        token = s.create()
        with mock.patch("tempfile.mkstemp", side_effect=OSError(30, "read-only")), mock.patch("os.unlink", side_effect=OSError(13, "no")):
            s.revoke(token)
        self.assertFalse(self.kept(now).valid(token))

    def test_boards_on_other_addresses_keep_their_own_file(self):
        p = [auth.sessions_path("/x/tasks.db", 4747, h).name for h in ("127.0.0.1", "0.0.0.0", "::1", "100.64.0.7")]
        self.assertEqual(p[0], "tasks.db.sessions-4747.json")
        self.assertEqual(len(set(p)), 4)
        self.assertFalse(any("/" in n or ":" in n for n in p))

    def test_a_full_disk_is_not_tried_again_at_every_click_and_a_jumping_clock_lengthens_no_lock(self):
        now = [1e9]
        s = self.kept(now)
        token = s.create()
        now[0] += 700
        with mock.patch("tempfile.mkstemp", side_effect=OSError(28, "full")) as tries:
            for _ in range(5):
                self.assertTrue(s.valid(token))
        self.assertEqual(tries.call_count, 1)
        real = auth.Sessions(path=self.file, max_failures=1)
        with mock.patch("time.time", return_value=0.0):
            self.assertTrue(real.begin_attempt("a"))
            self.assertFalse(real.begin_attempt("a"))
        self.assertLess(real._locked["a"][0] - time.monotonic(), auth.LOGIN_WINDOW + 1)

    def test_a_good_login_clears_the_count(self):
        s = auth.Sessions(max_failures=2)
        s.begin_attempt()
        s.create()
        self.assertEqual([s.begin_attempt(), s.begin_attempt(), s.begin_attempt()], [True, True, False])

    @unittest.skipIf(WINDOWS, "test_windows.py has its own")
    def test_the_auth_file_is_the_accounts_own_and_has_no_environment_override(self):
        auth.PATH_OVERRIDE = None
        import pwd
        with mock.patch.dict(os.environ, {"HOME": "/tmp/elsewhere", "FTASK_AUTH_FILE": "/tmp/own.json"}):
            self.assertEqual(auth.auth_path(), paths.config_dir_at(Path(pwd.getpwuid(os.getuid()).pw_dir)) / "founder-auth.json")


class RestartTests(TempDbCase):
    def test_the_served_board_keeps_its_sign_ins_over_a_restart(self):
        """`ftask serve` twice on one database and one port, as systemd does it."""
        with socket.socket() as p:
            p.bind(("127.0.0.1", 0))
            port = p.getsockname()[1]
        servers = []
        real = server.make_server

        def remember(*a, **kw):
            servers.append(real(*a, **kw))
            servers[-1].quiet = True
            return servers[-1]

        def ask(token):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
            try:
                c.request("GET", "/api/tasks", headers={"X-Ftask-Session": token})
                return c.getresponse().status
            finally:
                c.close()
        token = None
        with mock.patch.object(server, "make_server", remember):
            for run in range(2):
                t = threading.Thread(target=server.serve, args=(self.db, "127.0.0.1", port), daemon=True)
                t.start()
                deadline = time.time() + 20
                while len(servers) <= run and time.time() < deadline:
                    time.sleep(0.02)
                if token is None:
                    token = servers[0].app.sessions.create()
                self.assertEqual(ask(token), 200)
                self.assertEqual(ask("x" + token), 401)
                servers[run].shutdown()
                t.join(20)
                servers[run].server_close()
        self.assertIsNot(servers[0].app.sessions, servers[1].app.sessions)


class CliRefusesFounderTests(AuthFileCase):
    def test_every_way_of_naming_the_founder_is_refused_and_records_nothing(self):
        self.ftask("add", "--project", "P", "--title", "T", "--key", "k",
                   "--step", "pick", "--choice", "yes", "--choice", "no", check=0)
        for args, env in [
            (("reply", "k", "yes", "--by", "founder"), {}),
            (("reply", "k", "yes", "--by", " FOUNDER "), {}),
            (("reply", "k", "yes"), {"FTASK_BY": "Founder"}),
            (("done", "k", "--by", "founder"), {}),
            (("note", "k", "hi", "--by", "founder"), {}),
            (("add", "--project", "P", "--title", "T2", "--key", "k2", "--by", "founder"), {}),
            (("reply", "k", "yes", "--by", "human"), {}),      # the docs' word for the person is reserved too
            (("done", "k"), {"FTASK_BY": " Human "}),
        ]:
            p = self.ftask(*args, env=env)
            self.assertEqual(p.returncode, 2, (args, p.stdout, p.stderr))
            self.assertIn("reserved", p.stderr)
        t = json.loads(self.ftask("show", "k", "--json", check=0).stdout)
        self.assertEqual((t["status"], t["answers"], t["note"]), ("open", {}, ""))
        self.assertEqual([e["actor"] for e in t["events"]], ["cli"])

    def test_json_tasks_cannot_name_the_founder_as_creator(self):
        for field in ("created_by", "by"):
            p = self.ftask("add", "--json", "-", input=json.dumps(
                {"project": "P", "title": "T", "key": "kx", field: "Founder"}))
            self.assertEqual(p.returncode, 2, p.stderr)
        self.assertEqual(self.ftask("show", "kx").returncode, 3)

    def test_other_actor_labels_still_work(self):
        self.ftask("add", "--project", "P", "--title", "T", "--key", "k", check=0)
        self.ftask("note", "k", "hello", "--by", "acme/claude", check=0)
        for sneaky in ("founder\x01", "Human\u200b", " founder "):
            self.assertEqual(self.ftask("note", "k", "x", "--by", sneaky).returncode, 2, repr(sneaky))
        t = json.loads(self.ftask("show", "k", "--json", check=0).stdout)
        self.assertEqual(t["events"][-1]["actor"], "acme/claude")

    def test_passphrase_command_refuses_without_a_terminal(self):
        p = self.ftask("passphrase", input="")
        self.assertEqual(p.returncode, 2)
        self.assertIn("without a terminal", p.stderr)


class BoardSignInTests(AuthFileCase):
    def setUp(self):
        super().setUp()
        auth.store_passphrase(PASSPHRASE)
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.store = self.srv.app.store
        self.t = self.store.upsert({"project": "P", "title": "T", "key": "k", "steps": [
            {"text": "pick", "choices": ["yes", "no"]}]}, actor="agent")["task"]

    def call(self, method, path, body=None, session=None, csrf=True):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": f"localhost:{self.port}", "Content-Type": "application/json"}
        if csrf:
            h["X-CSRF-Token"] = self.srv.app.token
        if session is not None:
            h["X-Ftask-Session"] = session
        c.request(method, path, body=None if body is None else json.dumps(body), headers=h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r.status, r, (json.loads(raw) if raw else None)

    def login(self, passphrase=PASSPHRASE):
        s, r, j = self.call("POST", "/api/login", {"passphrase": passphrase})
        self.assertIsNone(r.getheader("Set-Cookie"))      # browsers send a localhost cookie to every port: there is none
        return s, j, (j or {}).get("session")

    def answer(self, session):
        return self.call("POST", f"/api/tasks/{self.t['id']}/answer", {"index": 0, "chosen": ["yes"], "seen": self.t["steps"][0]}, session=session)

    def test_a_board_write_without_a_session_is_refused_and_records_nothing(self):
        for session in (None, "forged", ""):
            s, _, j = self.answer(session)
            self.assertEqual((s, j["code"]), (401, "login"))
        self.assertEqual(self.store.get(self.t["id"])["answers"], {})
        self.assertEqual([e["kind"] for e in self.store.task_events(self.t["id"])], ["created"])

    def test_wrong_passphrase_gives_no_session_and_five_wrong_ones_lock_the_login(self):
        for _ in range(5):
            s, j, session = self.login("wrong passphrase here")
            self.assertEqual((s, session), (401, None))
        s, j, session = self.login(PASSPHRASE)
        self.assertEqual((s, session), (429, None))

    def test_signed_in_answer_is_recorded_as_the_founder_with_the_ui_marker(self):
        s, j, session = self.login()
        self.assertEqual((s, j["signed_in"]), (200, True))
        s, _, j = self.answer(session)
        self.assertEqual(s, 200)
        ev = [e for e in self.store.task_events(self.t["id"]) if e["kind"] == "answer"][-1]
        self.assertEqual((ev["actor"], ev["detail"]["chosen"], ev["detail"]["via"]), ("founder", ["yes"], "ui-session"))

    def test_the_marker_is_only_on_ui_events_and_not_set_by_other_store_calls(self):
        self.store.set_note(self.t["id"], "x", actor="acme/claude")
        ev = self.store.task_events(self.t["id"])[-1]
        self.assertNotIn("via", ev["detail"])
        self.assertIsNone(st.VIA.get())

    def test_logout_ends_the_session(self):
        _, _, session = self.login()
        self.assertEqual(self.answer(session)[0], 200)
        self.assertEqual(self.call("POST", "/api/logout", {}, session=session)[0], 200)
        self.assertEqual(self.answer(session)[0], 401)

    def test_a_file_that_arrives_after_the_session_ended_is_not_kept(self):
        token = self.login()[2]
        s = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        self.addCleanup(s.close)
        s.sendall((f"POST /api/tasks/{self.t['id']}/upload?name=a.txt HTTP/1.1\r\nHost: localhost:{self.port}\r\nContent-Type: application/octet-stream\r\n"
                   f"X-CSRF-Token: {self.srv.app.token}\r\nX-Ftask-Session: {token}\r\nContent-Length: 5\r\n\r\n").encode())
        time.sleep(0.5)
        auth.store_passphrase("a different long passphrase", PASSPHRASE)
        s.sendall(b"hello")
        self.assertIn(b" 401 ", s.recv(4096).split(b"\r\n")[0])
        self.assertEqual(self.store.get(self.t["id"])["files"], [])

    def test_a_change_whose_body_arrives_after_the_session_ended_is_refused(self):
        token = self.login()[2]
        body = b'{"note": "too late"}'
        s = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        self.addCleanup(s.close)
        s.sendall((f"POST /api/tasks/{self.t['id']}/note HTTP/1.1\r\nHost: localhost:{self.port}\r\nContent-Type: application/json\r\n"
                   f"X-CSRF-Token: {self.srv.app.token}\r\nX-Ftask-Session: {token}\r\nContent-Length: {len(body)}\r\n\r\n").encode())
        time.sleep(0.5)                          # the headers have been read and the session was still good
        auth.store_passphrase("a different long passphrase", PASSPHRASE)
        s.sendall(body)
        self.assertIn(b" 401 ", s.recv(4096).split(b"\r\n")[0])
        self.assertEqual(self.store.get(self.t["id"])["note"], "")

    def test_a_new_passphrase_ends_every_session(self):
        """Someone who learned the old passphrase signed in before it was changed."""
        token = self.login()[2]
        link = self.srv.app.sessions.link_for(token)
        self.assertEqual(self.call("GET", "/api/tasks", session=token)[0], 200)
        auth.store_passphrase("a different long passphrase", PASSPHRASE)
        self.assertEqual(self.call("GET", "/api/tasks", session=token)[0], 401)
        self.assertEqual(self.call("POST", f"/api/tasks/{self.t['id']}/note", {"note": "x"}, session=token)[0], 401)
        self.assertFalse(self.srv.app.sessions.valid_link(link))
        self.assertFalse(self.srv.app.sessions.known(token, link))
        self.assertEqual(self.login()[0], 401)
        self.assertEqual(self.call("GET", "/api/tasks", session=self.login("a different long passphrase")[2])[0], 200)

    def test_a_sign_in_that_overlaps_the_change_gets_no_lasting_session(self):
        """The old passphrase is checked, it is changed, and only then is the session made."""
        real = auth.verify

        def slow(p):
            ok = real(p)
            auth.store_passphrase("a different long passphrase", PASSPHRASE)
            return ok
        with mock.patch.object(auth, "verify", slow):
            tok = self.login()[2]
        self.assertEqual(self.call("GET", "/api/tasks", session=tok or "none")[0], 401)

    def test_an_auth_file_that_is_gone_ends_the_sessions_too(self):
        token = self.login()[2]
        auth.auth_path().unlink()
        self.assertEqual(self.call("GET", "/api/tasks", session=token)[0], 401)

    def test_a_cookie_is_not_a_credential(self):
        _, _, session = self.login()
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("POST", f"/api/tasks/{self.t['id']}/answer", body=json.dumps({"index": 0, "chosen": ["yes"]}),
                  headers={"Host": f"localhost:{self.port}", "Content-Type": "application/json",
                           "X-CSRF-Token": self.srv.app.token, "Cookie": f"ftask_session={session}"})
        self.assertEqual(c.getresponse().status, 401)
        c.close()

    def test_parallel_wrong_guesses_are_capped_by_the_limit(self):
        results = []

        def guess():
            results.append(self.login("wrong passphrase here")[0])
        threads = [threading.Thread(target=guess) for _ in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(results).count(401), 5)
        self.assertEqual(sorted(results).count(429), 7)

    def test_login_without_a_configured_passphrase_says_how_to_set_one(self):
        self.auth_file.unlink()
        s, _, j = self.call("POST", "/api/login", {"passphrase": "anything at all"})
        self.assertEqual(s, 503)
        self.assertIn("ftask passphrase", j["error"])

    def test_login_still_needs_the_csrf_token(self):
        s, _, j = self.call("POST", "/api/login", {"passphrase": PASSPHRASE}, csrf=False)
        self.assertEqual((s, j["code"]), (403, "csrf"))

    def test_session_endpoint_reports_state(self):
        s, _, j = self.call("GET", "/api/session")
        self.assertEqual((s, j), (200, {"signed_in": False, "passphrase_set": True}))
        _, _, session = self.login()
        self.assertTrue(self.call("GET", "/api/session", session=session)[2]["signed_in"])


if __name__ == "__main__":
    unittest.main()
