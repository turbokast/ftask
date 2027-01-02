import contextlib
import io
import os
import plistlib
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import ROOT, TempDbCase, WINDOWS, eventually
from ftask import service

STAND_IN = """import os, plistlib, shlex, signal, subprocess, sys, time
E, said = os.environ, " ".join(sys.argv[1:])
with open(E["SAID"], "a") as f:
    f.write(said + "\\n")
if E["FAILS"] and E["FAILS"] in sys.argv:
    sys.exit("no luck")
def running():
    try:
        pid = int(open(E["PIDFILE"]).read())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return 0
def stop():
    pid = running()
    if pid:
        os.kill(pid, signal.SIGKILL)
        for _ in range(200):
            if not running(): break
            time.sleep(0.05)
    return pid
def start():
    if running() or not E["RUNS"]: return
    env, raw = dict(E), open(E["UNIT"], "rb").read()
    if E["UNIT"].endswith(".plist"):
        p = plistlib.loads(raw); argv = p["ProgramArguments"]; env.update(p["EnvironmentVariables"])
    else:
        lines = raw.decode().splitlines(); argv = shlex.split(next(x[10:] for x in lines if x.startswith("ExecStart=")))
        env.update(shlex.split(x[12:])[0].split("=", 1) for x in lines if x.startswith("Environment="))
    if E.get("ONLY") and E["ONLY"] not in argv: return
    if os.fork(): return                                     # the board belongs to nobody who waits for it, so a killed one is gone at once
    os.setsid()
    n = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2): os.dup2(n, fd)
    open(E["PIDFILE"], "w").write(str(os.getpid()))
    os.execve(argv[0], argv, env)
if "is-active" in said:
    print("active" if running() else "inactive"); sys.exit(0 if running() else 3)
if "stop" in said or "bootout" in said or "disable" in said:
    sys.exit(0 if stop() or "bootout" not in said else 3)
if "restart" in said: stop()
if "start" in said or "bootstrap" in said or "--now" in said: start()
"""


class RenderTests(unittest.TestCase):
    def test_systemd_quotes_awkward_paths(self):
        unit = service.render_systemd(["/opt/my tools/ftask", "serve", "--port", "4747"], {"FTASK_DB": "/data/a b/t.db"})
        self.assertIn('ExecStart="/opt/my tools/ftask" serve --port 4747', unit)
        self.assertIn('Environment="FTASK_DB=/data/a b/t.db"', unit)
        self.assertIn("WantedBy=default.target", unit)

    def test_launchd_plist_roundtrips(self):
        text = service.render_launchd(["/usr/local/bin/ftask", "serve"], {"FTASK_DB": "/x/t.db"}, log=Path("/tmp/ftask.log"))
        d = plistlib.loads(text.encode())
        self.assertEqual(d["Label"], service.LAUNCHD_LABEL)
        self.assertEqual(d["ProgramArguments"], ["/usr/local/bin/ftask", "serve"])
        self.assertEqual(d["EnvironmentVariables"]["FTASK_DB"], "/x/t.db")
        self.assertTrue(d["RunAtLoad"])


@unittest.skipIf(WINDOWS, "the managers of other systems")
class CliServiceTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.home = Path(tempfile.mkdtemp(dir=self.tmp))
        self.isolated = {"HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home / "cfg")}

    def test_print_writes_nothing(self):
        p = self.ftask("service", "install", "--print", "--manager", "systemd", env=self.isolated, check=0)
        self.assertIn("ExecStart=", p.stdout)
        self.assertFalse((self.home / "cfg").exists())

    def test_install_no_start_then_uninstall_systemd(self):
        self.ftask("service", "install", "--manager", "systemd", "--no-start", "--port", "4999", env=self.isolated, check=0)
        unit = self.home / "cfg/systemd/user/ftask.service"
        self.assertIn("--port 4999", unit.read_text())
        self.assertIn(self.db, unit.read_text())  # FTASK_DB set at install time is carried into the unit

    def test_install_carries_allow_host_into_the_unit(self):
        p = self.ftask("service", "install", "--print", "--manager", "systemd",
                       "--allow-host", "box.example.ts.net", "--allow-host", "other.lan", env=self.isolated, check=0)
        self.assertIn("--allow-host box.example.ts.net --allow-host other.lan", p.stdout)

    def test_a_python_without_scrypt_replaces_nothing(self):
        unit = self.home / "Library/LaunchAgents/ftask.serve.plist"
        with mock.patch.dict(os.environ, self.isolated), mock.patch.object(service.auth.hashlib, "scrypt", None), \
                mock.patch.object(service, "_run", side_effect=AssertionError("touched the service")):
            with self.assertRaisesRegex(service.FtaskError, "without scrypt"):
                service.install("launchd", "127.0.0.1", 4999, False, True)
        self.assertFalse(unit.exists())

    def test_install_no_start_launchd(self):
        self.ftask("service", "install", "--manager", "launchd", "--no-start", env=self.isolated, check=0)
        plist = self.home / "Library/LaunchAgents/ftask.serve.plist"
        self.assertEqual(plistlib.loads(plist.read_bytes())["ProgramArguments"][-5:-3], ["serve", "--host"])

    def manager(self, name, fail="", runs=True):
        """A stand-in service manager, first in PATH: it writes down what it was asked, the calls that name `fail` fail, and it runs the
        board that the installed file names (`runs`), as the real one does."""
        box = self.tmp / "managers"
        box.mkdir(exist_ok=True)
        (box / name).write_text("#!%s\n%s" % (sys.executable, STAND_IN))
        (box / name).chmod(0o755)
        said = self.tmp / "said"
        said.write_text("")
        env = {**self.isolated, "PATH": f"{box}:/usr/bin:/bin", "SAID": str(said), "FAILS": fail, "RUNS": "1" if runs else "", "PIDFILE": str(self.tmp / "pid"),
               "UNIT": str(self.home / ("cfg/systemd/user/ftask.service" if name == "systemctl" else "Library/LaunchAgents/ftask.serve.plist")),
               "PYTHONPATH": str(ROOT)}
        self.addCleanup(subprocess.run, [str(box / name), "stop"], env={**os.environ, **env, "FAILS": ""})
        return env, lambda: said.read_text().splitlines()

    def port(self, taken=None):
        """A port that is free on both addresses of localhost; `taken`: with a listener of somebody else's on this one."""
        with socket.socket() as a:
            a.bind(("127.0.0.1", 0))
            n = a.getsockname()[1]
        if taken:
            s = socket.socket(socket.AF_INET6 if ":" in taken else socket.AF_INET)
            self.addCleanup(s.close)
            s.bind((taken, n))
            s.listen()
        return str(n)

    def install(self, env, port, manager="systemd", **kw):
        return self.ftask("service", "install", "--manager", manager, "--port", port, env=env, **kw)

    def test_install_starts_the_board_and_a_second_one_restarts_it_with_the_new_settings(self):
        unit = self.home / "cfg/systemd/user/ftask.service"
        first, second = self.port(), self.port()
        for port, before in ((first, []), (second, ["--user stop ftask.service"]), (second, ["--user stop ftask.service"])):
            env, said = self.manager("systemctl")
            p = self.install(env, port, check=0)
            self.assertIn("--port " + port, unit.read_text())
            self.assertIn("running: http://127.0.0.1:" + port, p.stdout)
            self.assertEqual(said(), ["--user is-active ftask.service", *before,
                                      "--user daemon-reload", "--user enable --now ftask.service", "--user restart ftask.service"])
            socket.create_connection(("127.0.0.1", int(port)), 5).close()

    def test_an_install_that_does_not_start_says_so_and_fails(self):
        env, _ = self.manager("systemctl", fail="enable")
        p = self.install(env, self.port())
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("no luck", p.stderr)
        self.assertNotIn("running", p.stdout)

    def test_a_board_that_never_comes_up_is_not_called_running(self):
        for name, manager, where in (("systemctl", "systemd", "journalctl --user -u ftask.service"), ("launchctl", "launchd", "serve.log")):
            env, _ = self.manager(name, runs=False)
            with mock.patch.dict(os.environ, {**env, "FTASK_DB": self.db}), mock.patch.object(service, "START_WAIT_S", 1), \
                    contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaisesRegex(service.FtaskError, "did not start; see .*" + where):
                service.install(manager, "127.0.0.1", int(self.port()), False, True)
            self.assertNotIn("running", out.getvalue())

    def test_a_port_somebody_has_on_either_address_is_said_and_nothing_is_installed(self):
        for name, manager in (("systemctl", "systemd"), ("launchctl", "launchd")):
            for at, shown in (("127.0.0.1", "127.0.0.1:"), ("::1", "[::1]:")):
                with self.subTest(manager + " " + at):
                    port = self.port(taken=at)
                    env, said = self.manager(name)
                    p = self.install(env, port, manager)
                    self.assertNotEqual(p.returncode, 0)
                    self.assertIn("something already listens on " + shown + port, p.stderr)
                    self.assertNotIn("running", p.stdout)
                    self.assertFalse(Path(env["UNIT"]).exists())
                    self.assertFalse([x for x in said() if "enable" in x or "bootstrap" in x])

    def test_a_refused_change_of_port_leaves_the_old_board_running(self):
        for name, manager in (("systemctl", "systemd"), ("launchctl", "launchd")):
            with self.subTest(manager):
                env, _ = self.manager(name)
                port = self.port()
                self.install(env, port, manager, check=0)
                before = Path(env["UNIT"]).read_text()
                self.assertNotEqual(self.install(env, self.port(taken="::1"), manager).returncode, 0)
                self.assertEqual(Path(env["UNIT"]).read_text(), before)
                eventually(lambda: service._answers("127.0.0.1", int(port)))
                subprocess.run([str(self.tmp / "managers" / name), "stop"], env={**os.environ, **env})

    def test_an_install_that_fails_half_way_brings_the_old_board_back(self):
        for name, manager, fail in (("systemctl", "systemd", "enable"), ("systemctl", "systemd", ""), ("launchctl", "launchd", "")):
            with self.subTest(manager + " " + fail):
                env, _ = self.manager(name)
                port, new = self.port(), self.port()
                self.install(env, port, manager, check=0)
                before = Path(env["UNIT"]).read_text()
                bad = {**env, "FAILS": fail, "ONLY": port}          # the new board does not come up, or the manager says no
                with mock.patch.dict(os.environ, {**bad, "FTASK_DB": self.db}), mock.patch.object(service, "START_WAIT_S", 5), \
                        contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaisesRegex(service.FtaskError, "board you had runs again"):
                    service.install(manager, "127.0.0.1", int(new), False, True)
                self.assertNotIn("running", out.getvalue())
                self.assertEqual(Path(env["UNIT"]).read_text(), before)
                eventually(lambda: service._answers("127.0.0.1", int(port)))
                subprocess.run([str(self.tmp / "managers" / name), "stop"], env={**os.environ, **env})
        with mock.patch.dict(os.environ, {**env, "FTASK_DB": self.db}), mock.patch.object(Path, "write_text", side_effect=OSError(28, "full")), \
                self.assertRaisesRegex(service.FtaskError, "full"):
            service.install("launchd", "127.0.0.1", int(new), False, True)

    def test_an_old_board_that_does_not_come_back_is_not_called_running(self):
        for name, manager in (("systemctl", "systemd"), ("launchctl", "launchd")):
            with self.subTest(manager):
                env, _ = self.manager(name)
                self.install(env, self.port(), manager, check=0)
                with mock.patch.dict(os.environ, {**env, "RUNS": "", "FTASK_DB": self.db}), mock.patch.object(service, "START_WAIT_S", 1), \
                        contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(service.FtaskError, "asked to start again, but it does not answer"):
                    service.install(manager, "127.0.0.1", int(self.port()), False, True)

    def test_on_windows_a_refused_install_starts_the_old_board_again(self):
        port, did = int(self.port(taken="::1")), []
        with mock.patch.object(service, "_need_windows"), mock.patch.object(service, "_stop_background", lambda: did.append("stop") or True), \
                mock.patch.object(service, "_start_background", lambda: did.append("start")), mock.patch.object(service, "background_argv", lambda: ["ftask"]), mock.patch.object(service, "_in_the_way", lambda *a: "[::1]:%d" % port), \
                mock.patch.object(service, "_write_json", side_effect=AssertionError), mock.patch.object(service, "_run_entry", side_effect=AssertionError), \
                self.assertRaisesRegex(service.FtaskError, "already listens"):
            service._install_windows("127.0.0.1", port, False, True, ())
        self.assertEqual(did, ["stop", "start"])
    def test_an_install_without_the_manager_writes_nothing_and_says_what_to_do(self):
        env = {**self.isolated, "PATH": str(self.tmp / "empty")}
        p = self.ftask("service", "install", "--manager", "systemd", env=env)
        self.assertEqual(p.returncode, 1)
        self.assertIn("systemctl not found", p.stderr)
        self.assertIn("ftask serve", p.stderr)
        self.assertFalse((self.home / "cfg/systemd/user/ftask.service").exists())
        self.ftask("service", "install", "--manager", "systemd", "--no-start", env=env, check=0)     # only writing it needs no manager
        self.assertTrue((self.home / "cfg/systemd/user/ftask.service").exists())

    def test_status_and_uninstall(self):
        env, said = self.manager("systemctl")
        self.install(env, self.port(), check=0)
        self.assertIn("active", self.ftask("service", "status", "--manager", "systemd", env=env, check=0).stdout)
        self.assertEqual(self.ftask("service", "status", "--manager", "systemd", env=self.manager("systemctl", fail="is-active")[0]).returncode, 3)
        env, said = self.manager("systemctl")
        self.ftask("service", "uninstall", "--manager", "systemd", env=env, check=0)
        self.assertFalse((self.home / "cfg/systemd/user/ftask.service").exists())
        self.assertEqual(said()[0], "--user disable --now ftask.service")

    def test_launchd_takes_the_old_board_out_before_it_puts_the_new_one_in(self):
        env, said = self.manager("launchctl")                        # nothing loaded yet: that is not a failure
        port = self.port()
        for _ in range(2):
            self.assertIn("running: http://127.0.0.1:" + port, self.install(env, port, "launchd", check=0).stdout)
        self.assertEqual([x.split()[0] for x in said()], ["bootout", "bootstrap"] * 2)
        self.assertTrue(said()[1].endswith("Library/LaunchAgents/ftask.serve.plist"), said())

    def test_snippet_and_version_need_no_database(self):
        p = self.ftask("snippet", check=0)
        self.assertIn("ftask wait", p.stdout)
        self.assertFalse(Path(self.db).exists())
        self.assertRegex(self.ftask("--version", check=0).stdout, r"^ftask \d+\.\d+\.\d+")

    def test_an_agent_cannot_act_as_the_human(self):
        self.ftask("add", "--project", "P", "--title", "T", "--key", "k", check=0)
        p = self.ftask("note", "k", "hello", "--by", "founder", check=2)
        self.assertIn("reserved for the web board", p.stderr)
        self.ftask("files", "k", "--from-founder", check=0)
        self.ftask("files", "k", "--from-human", check=0)
        p = self.ftask("note", "k", "hello", "--by", "human", check=2)
        self.assertIn("reserved for the web board", p.stderr)


if __name__ == "__main__":
    unittest.main()
