"""What only Windows does. The rest of the suite runs there too; these are the parts that differ."""
import io
import json
import os
import socket
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from helpers import FTASK, ROOT, TempDbCase, eventually
from ftask import ask, auth, files, hooks, osdep, paths, server, service, settings
from ftask import store as st

AWKWARD = "Zoë & Søn £5 100% ^ | <ok> \"q\" 日本 %PATH% !x!"


class EverywhereTests(TempDbCase):
    """The shared code of osdep.py, on whatever system this is."""

    def test_a_process_is_seen_alive_and_then_gone_and_is_not_disturbed(self):
        p = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
        start = osdep.pid_start(p.pid)
        for _ in range(3):
            self.assertTrue(osdep.pid_alive(p.pid, start))
        self.assertIsNone(p.poll())
        if start:
            self.assertFalse(osdep.pid_alive(p.pid, "1"))      # the number was used again by another process
        p.communicate(b"\n")
        self.assertEqual(p.returncode, 0)
        self.assertFalse(osdep.pid_alive(p.pid, start))

    def test_settings_written_by_notepad_or_powershell_are_read(self):
        f = self.tmp / "s.json"
        for enc in ("utf-8", "utf-8-sig", "utf-16"):
            f.write_text('{"a": "Zoë"}', encoding=enc)
            self.assertEqual(json.loads(osdep.read_text(f)), {"a": "Zoë"})

    def test_a_changed_attachment_replaces_the_old_one_and_is_still_there(self):
        s = st.Store(self.db)
        s.upsert({"project": "P", "title": "T", "key": "p/t"}, actor="a")
        f = self.tmp / "a.bin"
        for data in (b"one\n\x1a\r\ntwo\n", b"changed\n\r\n\x1a"):
            f.write_bytes(data)
            got = s.attach_path("p/t", str(f))["file"]
            d, h, size = s.open_file(got["id"])
            with h:
                self.assertEqual((h.read(), size), (data, len(data)))

    def test_the_instructions_are_added_once_and_as_utf8(self):
        f = self.tmp / "AGENTS.md"
        f.write_bytes("Mine: Zoë".encode())
        for said in ("added", "already"):
            self.assertIn(said, self.ftask("snippet", "--append", str(f), check=0).stdout)
        text = f.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("Mine: Zoë\n\n## Tasks for the human"))
        self.assertEqual(text.count("## Tasks for the human"), 1)
        f.write_text("x", encoding="utf-16")
        self.ftask("snippet", "--append", str(f), check=2)

    def test_background_service_needs_windows(self):
        if not osdep.WINDOWS:
            self.ftask("service", "install", "--manager", "windows", check=2)
        self.assertIn("_background", self.ftask("service", "install", "--manager", "windows", "--print", check=0).stdout)

    def test_batch_files_never_get_text_cmd_would_run(self):
        with mock.patch.object(osdep, "WINDOWS", True):
            osdep.check_batch_args([r"C:\x\claude.cmd", "-p", "plain words"])
            osdep.check_batch_args([r"C:\x\claude.exe", 'a" & calc'])
            for bad in ('a" & calc', "%PATH%", "two\nlines", "a|b", "!x!"):
                with self.assertRaises(OSError):
                    osdep.check_batch_args([r"C:\x\claude.cmd", bad])


class InboxHookTests(TempDbCase):
    """docs/hooks/inbox-hook.example keeps every reply, whatever is in it."""

    def run_hook(self, cwd):
        env = {k: v for k, v in self.env().items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
        env.update(FTASK_INBOX=str(self.tmp / "inbox.jsonl"), **({} if osdep.WINDOWS else {"LC_ALL": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"}))
        return subprocess.run([sys.executable, str(ROOT / "docs/hooks/inbox-hook.example")], input=json.dumps({"cwd": cwd, "session_id": "new"}).encode(),
                              capture_output=True, env=env, timeout=30)

    def test_any_letters_arrive_and_folders_match_as_the_system_sees_them(self):
        owner, here = (r"C:\Work\Shop", r"c:\work\shop\sub") if osdep.WINDOWS else ("/work/shop", "/work/shop/sub")
        inbox = self.tmp / "inbox.jsonl"
        inbox.write_text("".join(json.dumps({"seq": i, "task_id": "abcdef", "text": AWKWARD, "cwd": c}, ensure_ascii=False) + "\n"
                                 for i, c in enumerate((owner, owner + "2"))), encoding="utf-8")
        r = self.run_hook(here)
        self.assertEqual(r.stderr, b"")
        self.assertIn(AWKWARD, json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(json.loads((self.tmp / "inbox.done.jsonl").read_text(encoding="utf-8"))["text"], AWKWARD)
        self.assertEqual([json.loads(x)["seq"] for x in inbox.read_text(encoding="utf-8").splitlines()], [1])


@unittest.skipUnless(osdep.WINDOWS, "Windows only")
class WindowsTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)
        self.s.upsert({"project": "P", "title": AWKWARD, "key": "p/t"}, actor="a")

    def log(self):
        p = self.data_dir / "hooks.log"
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def test_file_names_windows_cannot_hold(self):
        for given, want in (("a:b.txt", "a_b.txt"), ("CON", "_CON"), ("nul.txt", "_nul.txt"), ("what?.pdf", "what_.pdf"),
                            ("com1.log", "_com1.log"), ("console.txt", "console.txt"), ("x. ", "x")):
            self.assertEqual(files.sanitize_name(given), want)
            r = self.s.ingest("p/t", io.BytesIO(b"x"), name=given, size=1, by="founder", direction="founder")
            self.assertTrue(Path(r["file"]["path"]).is_file())
        long = self.s.ingest("p/t", io.BytesIO(b"x"), name="n" * 300 + ".pdf", size=1, by="founder", direction="founder")
        self.assertTrue(long["file"]["path"].endswith(".pdf"))

    def test_an_attachment_open_elsewhere_is_a_clear_error_and_keeps_the_old_one(self):
        f = self.tmp / "a.txt"
        f.write_text("old")
        got = self.s.attach_path("p/t", str(f))["file"]
        f.write_text("new")
        with open(got["path"], "rb") as held:
            p = self.ftask("attach", "p/t", str(f))
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("open in another program", p.stderr)
            self.assertEqual(held.read(), b"old")
        self.assertEqual(self.ftask("attach", "p/t", str(f)).returncode, 0)
        self.assertEqual(Path(got["path"]).read_text(), "new")

    def test_an_attachment_open_elsewhere_is_not_half_removed(self):
        f = self.tmp / "a.txt"
        f.write_text("private")
        got = self.s.attach_path("p/t", str(f))["file"]
        with open(got["path"], "rb"):
            with self.assertRaises(st.StorageError):
                self.s.remove_file(got["id"])
            self.assertEqual(len(self.s.get("p/t")["files"]), 1)
        self.s.remove_file(got["id"])
        self.assertFalse(Path(got["path"]).exists())
        self.assertEqual(self.s.get("p/t")["files"], [])

    def test_a_removal_that_fails_at_the_last_moment_keeps_the_file_and_one_that_works_spares_the_next(self):
        f = self.tmp / "a.txt"
        f.write_text("private")
        got = self.s.attach_path("p/t", str(f))["file"]
        with mock.patch.object(st._Tx, "__exit__", side_effect=st.DatabaseBusy("no")), self.assertRaises(st.DatabaseBusy):
            self.s.remove_file(got["id"])
        self.assertEqual(Path(got["path"]).read_text(), "private")
        real = osdep.Removal.finish

        def late(held):                    # another upload of that name, between the removal and its clean-up
            self.s.ingest("p/t", io.BytesIO(b"new"), name="a.txt", size=3)
            return real(held)
        with mock.patch.object(osdep.Removal, "finish", late):
            self.s.remove_file(got["id"])
        (left,) = self.s.get("p/t")["files"]
        self.assertEqual(Path(left["path"]).read_text(), "new")
        self.assertEqual(list(Path(left["path"]).parent.iterdir()), [Path(left["path"])])
        self.s.remove_file(left["id"])
        self.assertFalse(Path(left["path"]).parent.exists())

    def test_a_process_is_ended_only_when_it_is_the_one_meant(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(p.kill)
        self.assertTrue(osdep.end_process(p.pid, "1"))             # that one ended long ago: this one has only its number
        self.assertIsNone(p.poll())
        self.assertTrue(osdep.end_process(p.pid, osdep.pid_start(p.pid)))
        self.assertIsNotNone(p.wait(5))

    def test_a_junction_is_not_used_as_a_task_folder(self):
        t = self.s.get("p/t")
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        root = files.files_root(self.db)
        root.mkdir(parents=True)
        subprocess.run(["cmd", "/c", "mklink", "/J", str(root / t["id"]), str(elsewhere)], check=True, capture_output=True)
        with self.assertRaises(st.StorageError):
            self.s.ingest("p/t", io.BytesIO(b"x"), name="a", size=1)
        self.assertEqual(os.listdir(elsewhere), [])

    def test_python_powershell_and_batch_hooks_run_and_plain_files_do_not(self):
        out = self.tmp / "out"
        out.mkdir()
        (self.hooks_dir / "on-any.py").write_text(
            f"import sys, os, pathlib\npathlib.Path(r'{out}', 'py').write_bytes(sys.stdin.buffer.read())\n", encoding="utf-8")
        (self.hooks_dir / "on-any.ps1").write_text(f"[IO.File]::WriteAllText('{out}\\ps1', $env:FTASK_TITLE)", encoding="utf-8")
        (self.hooks_dir / "on-any.cmd").write_text(f'@echo %FTASK_EVENT%> "{out}\\cmd"\n', encoding="utf-8")
        (self.hooks_dir / "on-any").write_text("not a program")
        self.s.set_status("p/t", "done", actor="founder")
        eventually(lambda: self.log().count("rc=0") == 3, timeout=40)
        self.assertEqual(json.loads((out / "py").read_text(encoding="utf-8"))["task_title"], AWKWARD)
        self.assertEqual((out / "ps1").read_text(encoding="utf-8"), AWKWARD)
        self.assertEqual((out / "cmd").read_text().strip(), "done")

    def test_notify_command_goes_through_cmd(self):
        out = self.tmp / "with space.txt"
        self.s.upsert({"project": "P", "title": "N", "key": "p/n", "notify_cmd": f'echo %FTASK_KEY% > "{out}" && echo again >> "{out}"'}, actor="a")
        self.s.set_status("p/n", "done", actor="founder")
        eventually(lambda: "rc=0" in self.log(), timeout=20)
        self.assertEqual(out.read_text().split(), ["p/n", "again"])

    def test_a_hook_that_hangs_is_ended_with_what_it_started(self):
        mark = self.tmp / "late"
        (self.hooks_dir / "on-any.py").write_text(
            "import subprocess, sys, time\n"
            f"subprocess.Popen([sys.executable, '-c', \"import time; time.sleep(6); open('{mark.as_posix()}', 'w')\"])\ntime.sleep(60)\n")
        with mock.patch.dict(os.environ, {"FTASK_HOOK_TIMEOUT": "2"}):
            self.s.set_status("p/t", "done", actor="founder")
        eventually(lambda: "TIMEOUT" in self.log(), timeout=20)
        time.sleep(6)
        self.assertFalse(mark.exists())

    def test_two_boards_cannot_share_a_port(self):
        srv = server.make_server(self.db, port=0)
        self.addCleanup(srv.server_close)
        port = srv.server_address[1]
        with self.assertRaises(OSError):
            server.make_server(self.db, port=port)
        x = socket.socket()
        self.addCleanup(x.close)
        x.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with self.assertRaises(OSError):
            x.bind(("127.0.0.1", port))
        p = self.ftask("serve", "--port", str(port))
        self.assertEqual(p.returncode, 1)
        self.assertIn("already running", p.stderr)

    def test_words_survive_a_pipe_both_ways(self):
        raw = json.dumps({"project": "P", "title": AWKWARD, "key": "p/u"}, ensure_ascii=False).encode()
        env = {k: v for k, v in self.env().items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
        for lead in (b"", b"\xef\xbb\xbf"):
            subprocess.run([sys.executable, FTASK, "add", "--json", "-"], input=lead + raw, env=env, check=True, capture_output=True)
            r = subprocess.run([sys.executable, FTASK, "show", "p/u", "--json"], env=env, check=True, capture_output=True)
            self.assertEqual(json.loads(r.stdout.decode("utf-8"))["title"], AWKWARD)

    def test_the_passphrase_file_is_the_accounts_own_whatever_the_environment_says(self):
        with mock.patch.object(auth, "PATH_OVERRIDE", None):
            real = auth.auth_path()
            with mock.patch.dict(os.environ, {"APPDATA": str(self.tmp), "USERPROFILE": str(self.tmp), "HOME": str(self.tmp)}):
                self.assertEqual(auth.auth_path(), real)
        self.assertEqual((real.name, real.parent.parent.name), ("founder-auth.json", "Roaming"))

    def test_other_users_cannot_read_what_ftask_keeps_in_the_profile(self):
        d = Path(os.environ["LOCALAPPDATA"]) / f"ftask-test-{os.getpid()}"
        try:
            s = st.Store(d / "tasks.db")
            s.upsert({"project": "P", "title": "T", "key": "p/t"}, actor="a")
            for p in (d, d / "tasks.db"):
                said = subprocess.run(["icacls", str(p)], capture_output=True, text=True, check=True).stdout
                for who in ("Everyone", "BUILTIN\\Users", "Authenticated Users"):
                    self.assertNotIn(who, said)
        finally:
            import shutil
            shutil.rmtree(d, ignore_errors=True)

    def test_this_computers_time_zone_is_known(self):
        from zoneinfo import ZoneInfo
        name = osdep.windows_time_zone()
        self.assertTrue(name)
        ZoneInfo(name)
        with mock.patch.dict(os.environ, {"FTASK_TIMEZONE": ""}):
            os.environ.pop("TZ", None)
            self.assertEqual(settings.tz_name(), name)

    def test_claude_from_npm_gets_the_board_text_without_cmd_reading_it(self):
        box = self.tmp / "npm"
        box.mkdir()
        (box / "claude.py").write_text(
            "import sys, pathlib\na = sys.argv\n"
            f"pathlib.Path(r'{self.tmp}', 'got').write_text(pathlib.Path(a[a.index('--system-prompt-file') + 1]).read_text('utf-8') + '|' + sys.stdin.buffer.read().decode('utf-8'), 'utf-8')\n"
            "assert a[a.index('--tools') + 1] == ''\nprint('shop')\n", encoding="utf-8")
        (box / "claude.cmd").write_text(f'@"{sys.executable}" "%~dp0claude.py" %*\n')
        with mock.patch.dict(os.environ, {"PATH": str(box) + os.pathsep + os.environ["PATH"]}):
            os.environ.pop("FTASK_ASK_PICKER", None)
            self.assertEqual(ask.run_claude(AWKWARD + "\nsecond", "words " + AWKWARD).strip(), "shop")
        self.assertEqual((self.tmp / "got").read_text("utf-8"), AWKWARD + "\nsecond|words " + AWKWARD)

    def test_a_program_in_the_current_folder_is_not_run(self):
        (self.tmp / "claude.cmd").write_text("@echo planted\n")
        old = os.getcwd()
        os.chdir(self.tmp)
        try:
            self.assertIsNone(osdep.find_program("claude", os.path.join(os.environ["SystemRoot"], "System32")))
        finally:
            os.chdir(old)

    def test_a_backup_is_whole_and_a_second_one_is_refused(self):
        dest = self.tmp / "b" / "copy.db"
        self.s.backup(dest)
        self.assertEqual(st.Store(dest).get("p/t")["title"], AWKWARD)
        with self.assertRaises(st.ValidationError):
            self.s.backup(dest)


@unittest.skipUnless(osdep.WINDOWS and os.environ.get("FTASK_TEST_SERVICE"), "changes this account's start-up apps: set FTASK_TEST_SERVICE")
class ServiceTests(TempDbCase):
    def test_install_start_restart_after_a_crash_and_uninstall(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        env = {"PYTHONPATH": str(ROOT), "LOCALAPPDATA": str(self.tmp)}
        self.addCleanup(lambda: self.ftask("service", "uninstall", env=env))
        self.assertIn("running", self.ftask("service", "install", "--port", str(port), env=env, check=0).stdout)
        self.assertIn("_background", service._run_entry())
        self.ftask("service", "status", env=env, check=0)
        self.ftask("service", "install", "--port", str(port), env=env, check=0)        # again: the old one gives way
        find = ("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*serve*--port*%d*' -and $_.CommandLine -notlike '*Get-Cim*' } "
                "| ForEach-Object { $_.ProcessId }" % port)

        def board():
            return subprocess.run(["powershell", "-NoProfile", "-Command", find], capture_output=True, text=True).stdout.split()
        first = board()
        self.assertTrue(first)
        for pid in first:
            osdep.taskkill(pid)
        eventually(lambda: service._answers("127.0.0.1", port), timeout=40)
        for db in ("other.db", None):                 # a second one gives up, whatever board its surroundings name
            extra = {**env, **({"FTASK_DB": str(self.tmp / db)} if db else {})}
            self.assertEqual(self.ftask("_background", env=extra).returncode, 0)
        self.assertFalse((self.tmp / "other.db").exists())
        boss = json.loads((self.tmp / "ftask" / "service-running.json").read_text())
        self.assertTrue(osdep.end_process(boss["pid"], boss["start"]))
        eventually(lambda: not service._answers("127.0.0.1", port), timeout=10)        # the board does not outlive it
        self.ftask("service", "status", env=env, check=3)
        self.ftask("service", "install", "--port", str(port), env=env, check=0)
        self.ftask("service", "uninstall", env=env, check=0)
        self.assertIsNone(service._run_entry())
        self.assertFalse(service._answers("127.0.0.1", port))
        self.ftask("service", "status", env=env, check=3)


if __name__ == "__main__":
    unittest.main()
