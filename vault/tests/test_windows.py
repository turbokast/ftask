"""The Windows half, on a real Windows: the key sealed by Windows, the access lists, running commands, the console."""
import base64
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import helpers
from ftask_vault import logins as lg
from ftask_vault import osdep, vault

VALUE = "sk-MARKER-7c1d9e42aa/+=&x"
CMD_VALUE = "sk-MARKER-7c1d9e42aa/+=x"  # no &: cmd puts a variable into the line first and then reads the line, so it would cut the value in two
PY = sys.executable


@unittest.skipUnless(osdep.WINDOWS, "Windows only")
class WinCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / "vault"
        p = mock.patch.dict(os.environ, {"FTASK_VAULT_DIR": str(self.dir)})
        p.start()
        self.addCleanup(p.stop)
        lg._key_cache.clear()

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = lg.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def tool(self, *argv, **kw):
        kw = {"capture_output": True, "timeout": 60, "stdin": subprocess.DEVNULL, **kw}
        return subprocess.run([PY, "-m", "ftask_vault", *argv], **kw)

    def icacls(self, *args):
        subprocess.run(["icacls", *map(str, args)], check=True, capture_output=True)


class KeyTest(WinCase):
    def test_a_login_is_sealed_and_opens_in_another_process(self):
        lg.encrypt_store()
        lg.save("shop", url="https://shop.example/login", username="me@shop.example", password=VALUE)
        blob = (self.dir / lg.KEY_WIN).read_bytes()
        self.assertNotIn(lg._key_cache[str(self.dir)], blob)
        for f in self.dir.rglob("*"):
            if f.is_file():
                self.assertNotIn(VALUE.encode(), f.read_bytes())
        r = subprocess.run([PY, "-c", "from ftask_vault import logins as l; print(l._load_full('shop')['password'])"], capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), VALUE, r.stderr)

    def test_sealing_is_for_this_account_not_the_machine(self):
        self.assertEqual(osdep._UI_FORBIDDEN, 1)
        blob = osdep.seal(b"k" * 32)
        self.assertEqual(osdep.unseal(blob), b"k" * 32)
        with mock.patch.object(osdep, "_ENTROPY", b"something else"), self.assertRaises(OSError):
            osdep.unseal(blob)
        with self.assertRaises(OSError):
            osdep.unseal(blob[:-1] + bytes([blob[-1] ^ 1]))

    def test_a_key_that_no_longer_opens(self):
        lg.encrypt_store()
        lg.save("shop", url="https://shop.example/", username="me", password=VALUE)
        vault.save("acme/api-key", VALUE)
        with self.assertRaisesRegex(lg.LoginError, "still opens"):
            lg.new_key()
        lg._key_cache.clear()
        key = self.dir / lg.KEY_WIN
        b = bytearray(key.read_bytes())
        b[-5] ^= 1
        key.write_bytes(bytes(b))
        code, _, err = self.cli("secret", "new", "x/y")
        self.assertEqual(code, 1)
        self.assertIn("new-key", err)
        code, out, err = self.cli("new-key")
        self.assertEqual(code, 0, err)
        self.assertIn("shop", out)
        self.assertIn("acme/api-key", out)
        self.assertIn("NEEDS SAVING AGAIN", self.cli("list")[1])
        lg.save("shop", url="https://shop.example/", username="me", password="another-pass-1", replace=True)
        self.assertEqual(lg._load_full("shop")["password"], "another-pass-1")

    def test_default_place_is_local_appdata_whatever_that_variable_says(self):
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": r"C:\elsewhere"}):
            os.environ.pop("FTASK_VAULT_DIR")
            d = lg.store_dir()
            os.environ["FTASK_VAULT_DIR"] = str(self.dir)
        self.assertEqual(str(d).lower(), os.path.join(os.environ["LOCALAPPDATA"], "ftask", "vault").lower())


    def test_first_saves_at_the_same_moment_share_one_key(self):
        go = str(Path(self.tmp.name) / "go")
        code = ("import os,sys,time\nfrom ftask_vault import logins as l\nwhile not os.path.exists(sys.argv[2]): time.sleep(0.001)\n"
                "l.encrypt_store(); l.save('n'+sys.argv[1], url='https://a.example/', username='u', password='pass-'+sys.argv[1])\n")
        ps = [subprocess.Popen([PY, "-c", code, str(i), go], stderr=subprocess.PIPE) for i in range(6)]
        time.sleep(3)
        Path(go).write_text("x")
        for p in ps:
            err = p.communicate(timeout=60)[1].decode()
            self.assertEqual(p.returncode, 0, err[-900:])
        self.assertEqual([lg._load_full(f"n{i}")["password"] for i in range(6)], [f"pass-{i}" for i in range(6)])

    def test_a_key_that_is_there_is_never_overwritten(self):
        lg.encrypt_store()
        old = (self.dir / lg.KEY_WIN).read_bytes()
        with self.assertRaises(lg.NoKey):
            lg._seal_new_key(self.dir)
        self.assertEqual((self.dir / lg.KEY_WIN).read_bytes(), old)
        self.assertFalse((self.dir / (lg.KEY_WIN + ".new")).exists())


class AccessTest(WinCase):
    def setUp(self):
        super().setUp()
        lg.encrypt_store()
        vault.save("acme/api-key", VALUE)
        self.file = self.dir / "values" / "acme@api-key.json"

    def test_nobody_else_is_in_the_lists(self):
        for p in (self.dir, self.dir / "values", self.file, self.dir / lg.KEY_WIN):
            self.assertEqual(osdep.others_with_access(p), "", p)
        out = subprocess.run(["icacls", str(self.dir)], capture_output=True, text=True).stdout
        self.assertNotIn("Everyone", out)
        self.assertNotIn("BUILTIN\\Users", out)

    def test_a_file_or_folder_opened_to_others_is_refused(self):
        for target in (self.file, self.dir / "values", self.dir, self.dir / lg.KEY_WIN):
            self.icacls(target, "/grant", "*S-1-1-0:(R)")  # Everyone
            lg._key_cache.clear()
            with self.assertRaises(lg.Unsafe, msg=str(target)):
                vault._load_value("acme/api-key")
            self.icacls(target, "/remove", "*S-1-1-0")
            self.assertEqual(vault._load_value("acme/api-key"), VALUE)

    def test_links_and_junctions_are_refused(self):
        away = Path(self.tmp.name) / "away"
        os.rename(self.dir / "values", away)
        subprocess.run(["cmd", "/c", "mklink", "/J", str(self.dir / "values"), str(away)], check=True, capture_output=True)
        with self.assertRaises(lg.Unsafe):
            vault._load_value("acme/api-key")
        os.rmdir(self.dir / "values")
        os.rename(away, self.dir / "values")
        moved = self.file.with_name("moved")
        os.rename(self.file, moved)
        os.symlink(moved, self.file)
        with self.assertRaises(lg.Unsafe):
            vault._load_value("acme/api-key")

    def test_device_names(self):
        for bad in ("con", "nul", "com1", "aux.prod"):
            with self.assertRaises(lg.Invalid):
                lg.validate_name(bad)
            with self.assertRaises(lg.Invalid):
                vault.validate_name(bad)
        vault.validate_name("acme/con")
        lg.validate_name("console")

    def test_replace_undo_and_audit(self):
        vault.save("acme/api-key", "the-second-value", replace=True)
        vault.restore_previous("acme/api-key")
        self.assertEqual(vault._load_value("acme/api-key"), VALUE)
        vault.record_exec("acme/api-key", "x.exe")
        row = vault._read_audit()[-1]
        self.assertEqual(row["name"], "acme/api-key")
        self.assertTrue(row["chain"] and row["chain"][0].lower().endswith(".exe"), row)

    def test_writers_and_readers_at_once(self):
        w = ("import sys\nfrom ftask_vault import vault as v\n"
             "for i in range(12):\n    v.save('acme/api-key', f'value-{sys.argv[1]}-{i:04d}', replace=True)\n")
        r = "from ftask_vault import vault as v\nfor i in range(60):\n    assert v._load_value('acme/api-key')\n"
        ps = [subprocess.Popen([PY, "-c", w, str(n)], stderr=subprocess.PIPE) for n in range(3)]
        ps += [subprocess.Popen([PY, "-c", r], stderr=subprocess.PIPE) for _ in range(2)]
        for p in ps:
            _, err = p.communicate(timeout=100)
            self.assertEqual(p.returncode, 0, err.decode()[-600:])
        self.assertEqual([n for n in os.listdir(self.dir / "values") if n.startswith(".tmp-")], [])


class ExecTest(WinCase):
    def setUp(self):
        super().setUp()
        lg.encrypt_store()
        vault.save("acme/api-key", VALUE)

    def ex(self, *argv, **kw):
        return self.tool("exec", "acme/api-key=API_KEY", "--", *argv, **kw)

    def test_the_command_gets_it_and_the_output_does_not_show_it(self):
        code = ("import os,sys,base64;v=os.environ['API_KEY'];print(len(v));print('plain '+v);sys.stderr.write('err '+v);"
                "print(base64.b64encode(v.encode()).decode());sys.stdout.flush();"
                "sys.stdout.buffer.write(('wide '+v).encode('utf-16-le'));sys.exit(7)")
        r = self.ex(PY, "-c", code)
        self.assertEqual(r.returncode, 7, r.stderr)
        self.assertTrue(r.stdout.startswith(str(len(VALUE)).encode()), r.stdout)
        for form in (VALUE.encode(), base64.b64encode(VALUE.encode()), VALUE.encode("utf-16-le")):
            self.assertNotIn(form, r.stdout + r.stderr)
        self.assertEqual(r.stdout.count(b"[secret acme/api-key]"), 3, r.stdout)

    def test_line_ends_and_characters_the_code_page_lacks(self):
        vault.save("acme/two-lines", "first-MARKER-line\nsecond-MARKER-line")
        r = self.tool("exec", "acme/two-lines=V", "--", PY, "-c", "import os;print(os.environ['V'])")
        self.assertEqual(r.stdout, b"[secret acme/two-lines]\r\n", r.stderr)
        vault.save("acme/two-lines", "first-MARKER\r\nsecond-MARKER", replace=True)
        r = self.tool("exec", "acme/two-lines=V", "--", PY, "-c", "import os;print(os.environ['V'])")
        self.assertEqual(r.stdout, b"[secret acme/two-lines]\r\n", r.stderr)
        vault.save("acme/two-lines", "one-MARKER\r\ntwo-MARKER\nthree-MARKER", replace=True)
        r = self.tool("exec", "acme/two-lines=V", "--", PY, "-c", "import os,io;print(io.TextIOWrapper(io.BytesIO(os.environ['V'].encode())).read())")
        self.assertEqual(r.stdout, b"[secret acme/two-lines]\r\n", r.stderr)
        self.assertIn("caf\u00e9??".encode("cp1252"), vault._forms("caf\u00e9??"))
        self.assertNotIn(b"status?", vault._forms("status\u00e9"))
        vault.save("acme/odd", "MARKER-\U0001F600-key-\u6771")
        for how in ("ascii:replace", "cp437:replace", "cp1252:backslashreplace", "utf-8"):
            r = self.tool("exec", "acme/odd=V", "--", PY, "-c", "import os;print(os.environ['V'])", env=dict(os.environ, PYTHONIOENCODING=how))
            self.assertNotIn(b"MARKER", r.stdout + r.stderr, how)

    def test_a_command_that_cannot_be_held_is_not_run(self):
        out = Path(self.tmp.name) / "ran"
        with mock.patch.object(osdep, "_AssignJob", lambda *a: 0), self.assertRaisesRegex(lg.LoginError, "could not start"):
            vault.run([("acme/api-key", "V")], [PY, "-c", f"open({str(out)!r},'w')"])
        time.sleep(1)
        self.assertFalse(out.exists())

    def test_both_powershells_and_cmd(self):
        vault.save("acme/api-key", CMD_VALUE, replace=True)
        for argv in (["powershell", "-NoProfile", "-Command", "\"key: $env:API_KEY\""], ["pwsh", "-NoProfile", "-Command", "\"key: $env:API_KEY\""],
                     ["cmd", "/c", "echo key: %API_KEY%"], ["cmd", "/u", "/c", "echo key: %API_KEY%"]):
            r = self.ex(*argv)
            text = (r.stdout + r.stderr).replace(b"\0", b"")
            self.assertNotIn(b"MARKER", text, argv)
            self.assertIn(b"[secret acme/api-key]", text, argv)

    def test_the_tool_run_from_powershell_keeps_the_double_dash(self):
        line = f"& '{PY}' -m ftask_vault exec acme/api-key=API_KEY -- '{PY}' -c 'import os; print(len(os.environ[''API_KEY'']))'"
        for sh in ("powershell", "pwsh"):
            r = subprocess.run([sh, "-NoProfile", "-Command", line], capture_output=True, timeout=60)
            self.assertEqual(r.stdout.strip(), str(len(VALUE)).encode(), r.stderr)

    def test_programs_are_found_by_ending_and_never_in_the_current_folder(self):
        vault.save("acme/api-key", CMD_VALUE, replace=True)
        work, bin_ = Path(self.tmp.name) / "work", Path(self.tmp.name) / "with space"
        work.mkdir()
        bin_.mkdir()
        (work / "planted.cmd").write_text("@echo planted\r\n")
        (bin_ / "mytool.cmd").write_text("@echo got %1 and %API_KEY%\r\n")
        env = dict(os.environ, PATH=str(bin_) + os.pathsep + os.environ["PATH"])
        r = self.ex("mytool", "two words", cwd=work, env=env)
        self.assertIn(b"two words", r.stdout, r.stderr)
        self.assertIn(b"[secret acme/api-key]", r.stdout)
        r = self.ex("planted", cwd=work, env=env)
        self.assertEqual(r.returncode, 1)
        self.assertIn(b"command not found", r.stderr)
        self.assertIn(b"planted", self.ex(r".\planted.cmd", cwd=work, env=env).stdout)
        r = self.ex("mytool", "a&calc", cwd=work, env=env)
        self.assertEqual((r.returncode, r.stdout), (1, b""))
        self.assertIn(b"batch file", r.stderr)
        self.assertIn(b"built into the shell", self.ex("no-such-tool").stderr)

    def test_variables(self):
        for bad in ("Path", "ComSpec", "SystemRoot", "PSModulePath", "TEMP"):
            with self.assertRaises(lg.Invalid):
                vault.parse_bindings([f"acme/api-key={bad}"])
        with self.assertRaises(lg.Invalid):
            vault.parse_bindings(["a=TOKEN", "b=token"])
        env = dict(os.environ, API_KEY="the-old-one")
        r = self.tool("exec", "acme/api-key=Api_Key", "--", PY, "-c", "import os;print(len(os.environ['API_KEY']))", env=env)
        self.assertEqual(r.stdout.strip(), str(len(VALUE)).encode())

    def test_exit_codes_and_much_output(self):
        r = self.ex(PY, "-c", "import os,sys;sys.stdout.write('x'*3000000+os.environ['API_KEY']+'y'*3000000)")
        self.assertEqual((r.returncode, len(r.stdout)), (0, 6000000 + len("[secret acme/api-key]")))
        big = 0xC000013A
        r = self.ex(PY, "-c", f"import ctypes;ctypes.windll.kernel32.ExitProcess({big})")
        self.assertEqual(r.returncode & 0xffffffff, big)

    def _marker_child(self, extra=""):
        out = Path(self.tmp.name) / "beat"
        stop = Path(self.tmp.name) / "stop"
        code = (f"import time,os\nfor i in range(300):\n    if os.path.exists({str(stop)!r}): break\n"
                f"    open({str(out)!r},'w').write(str(i)); time.sleep(0.1)\n")
        self.addCleanup(time.sleep, 1)   # last in, first out: say stop, give it a second, then the folder can go
        self.addCleanup(stop.touch)
        return out, code

    def test_killing_the_tool_ends_the_command_with_the_secret(self):
        out, code = self._marker_child()
        p = subprocess.Popen([PY, "-m", "ftask_vault", "exec", "acme/api-key", "--", "cmd", "/c", PY, "-c", "exec(open('child.py').read())"],
                             cwd=self.tmp.name, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        (Path(self.tmp.name) / "child.py").write_text(code)
        helpers.eventually(out.exists, 30)
        p.kill()
        p.communicate(timeout=20)
        time.sleep(1)
        a = out.read_text()
        time.sleep(1)
        self.assertEqual(out.read_text(), a)

    def test_ctrl_break_ends_the_command(self):
        import signal
        out, code = self._marker_child()
        (Path(self.tmp.name) / "child.py").write_text("import signal\nsignal.signal(signal.SIGBREAK, signal.SIG_IGN)\n" + code)
        p = subprocess.Popen([PY, "-m", "ftask_vault", "exec", "acme/api-key", "--", PY, "child.py"], cwd=self.tmp.name, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        helpers.eventually(out.exists, 30)
        p.send_signal(signal.CTRL_BREAK_EVENT)
        p.communicate(timeout=20)
        a = out.read_text()
        time.sleep(1)
        self.assertEqual(out.read_text(), a)

    def test_something_left_running_on_purpose_keeps_running(self):
        out, code = self._marker_child()
        (Path(self.tmp.name) / "child.py").write_text(code)
        r = self.ex(PY, "-c", "import subprocess,sys;subprocess.Popen([sys.executable,'child.py'],stdin=-3,stdout=-3,stderr=-3)", cwd=self.tmp.name)
        self.assertEqual(r.returncode, 0, r.stderr)
        helpers.eventually(out.exists, 20)
        a = out.read_text()
        helpers.eventually(lambda: out.read_text() not in ("", a), 10)


class ConsoleTest(WinCase):
    def test_nul_is_not_a_person(self):
        for argv in (["add", "shop"], ["secret", "set", "a/b"], ["rm", "shop"]):
            r = self.tool(*argv, timeout=20)
            self.assertEqual(r.returncode, 1)
            self.assertIn(b"PowerShell or Command Prompt", r.stderr)

    def test_a_login_saved_in_a_real_console(self):
        try:
            import winpty
        except ImportError:
            self.skipTest("pywinpty is not installed")
        p = winpty.PtyProcess.spawn([PY, "-m", "ftask_vault", "add", "shop"], env=dict(os.environ), dimensions=(40, 200))
        seen = ""

        def until(text):
            nonlocal seen
            end = time.time() + 30
            while text not in seen:
                self.assertLess(time.time(), end, seen)
                seen += p.read(4096)
        for ask, say in (("Login page URL", "https://shop.example/login"), ("Username", "me@shop.example"), ("Password", VALUE + "£"),
                         ("authenticator", ""), ("Note", ""), ("Other host names", "")):
            until(ask)
            time.sleep(0.3)
            p.write(say + "\r")
        until("saved shop")
        self.assertNotIn("MARKER", seen)
        self.assertEqual(lg._load_full("shop")["password"], VALUE + "£")

    def test_ctrl_v_that_does_not_paste_is_not_saved(self):
        with mock.patch("getpass.getpass", return_value="\x16"), self.assertRaisesRegex(lg.LoginError, "right click"):
            lg._hidden("Password: ")
        with mock.patch("getpass.getpass", return_value="a\ud83d\ude00"):
            self.assertEqual(lg._hidden("Password: "), "a\U0001F600")

    def test_what_is_not_for_windows_says_so(self):
        self.assertIn("Linux only", self.cli("broker-setup")[2])
        lg.encrypt_store()
        vault.save("acme/api-key", VALUE)
        with self.assertRaisesRegex(lg.Invalid, "Windows yet"):
            vault._put_ssm("/x/y", VALUE, label="acme/api-key")
        self.assertIn("Windows yet", self.cli("secret", "to-aws", "acme/api-key", "/x/y")[2])

    def test_names_outside_the_code_page_print_into_a_pipe(self):
        lg.encrypt_store()
        lg.save("shop", url="https://shop.example/", username="Łukasz 東", password=VALUE)
        r = self.tool("list")
        self.assertIn("Łukasz 東".encode(), r.stdout, r.stderr)
        self.assertEqual(json.loads(self.tool("show", "shop").stdout)["username"], "Łukasz 東")


if __name__ == "__main__":
    unittest.main()
