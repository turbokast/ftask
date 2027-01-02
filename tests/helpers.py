import http.client
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

WINDOWS = os.name == "nt"
if WINDOWS:          # tests read and write UTF-8, as ftask does
    os.environ.setdefault("PYTHONUTF8", "1")
PRIVATE = 0o666 if WINDOWS else 0o600      # there the folder keeps others out, and a mode says only "may be written"
GIT_SH = r"C:\Program Files\Git\bin\bash.exe"       # the hooks in these tests are shell scripts; Windows runs them through Git's
ROOT = Path(__file__).resolve().parent.parent
FTASK = str(ROOT / "bin" / "ftask")
sys.path.insert(0, str(ROOT))
os.environ["FTSECRETS_SOCKET"] = "off"  # the tests never talk to a real broker, whatever this machine has installed


def _with_session(token):
    original = http.client.HTTPConnection.request

    def request(conn, method, url, body=None, headers=None, **kw):
        headers = dict(headers or {})
        headers.setdefault("X-Ftask-Session", token)
        return original(conn, method, url, body, headers, **kw)
    return original, request


def eventually(fn, timeout=10.0, interval=0.05):
    """Poll fn() until it returns something truthy (returned), or fail after `timeout` seconds."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = fn()
        if v:
            return v
        time.sleep(interval)
    raise AssertionError("condition not met within %.1fs" % timeout)


def config_env(config, data=None):
    """The variables that move ftask's folders, on every system."""
    if sys.platform == "darwin":                # one folder for both there, below the home: links make it <config>/ftask, and <data>/ftask the same
        (Path(config) / "Library").mkdir(parents=True, exist_ok=True)
        for link in (Path(config) / "Library/Application Support", *([Path(data)] if data else [])):
            if not link.exists():
                link.symlink_to(config, target_is_directory=True)
        return {"HOME": str(config)}
    e = {"XDG_CONFIG_HOME": str(config), "APPDATA": str(config)}
    return {**e, "XDG_DATA_HOME": str(data), "LOCALAPPDATA": str(data)} if data else e


def shell_script(p, body, tmp):
    """An executable shell script at `p`; on Windows a .cmd there that hands it to Git's shell."""
    if WINDOWS:
        real = p.with_name(p.name + ".script")
        real.write_text(re.sub(re.escape(str(tmp)) + r"[^\s\"';]*", lambda m: m[0].replace("\\", "/"), body), encoding="utf-8", newline="\n")
        p = p.with_name(p.name + ".cmd")
        p.write_text(f'@"{GIT_SH}" "{real.as_posix()}" %*\r\n', encoding="utf-8", newline="")
        return p
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(0o755)
    return p


class TempDbCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._clean)
        self.tmp = Path(self._tmp.name)
        self.db = os.path.join(self._tmp.name, "sub", "tasks.db")  # parent dir does not exist yet
        self.data_dir = Path(self.db).parent
        self.hooks_dir = self.tmp / "hooks"  # never the real ~/.config/founder-tasks/hooks
        self.hooks_dir.mkdir()
        saved = {k: os.environ.get(k) for k in ("FTASK_HOOKS_DIR", "FTASK_DB", "FTASK_BY", "FTASK_IN_HOOK")}
        os.environ["FTASK_HOOKS_DIR"] = str(self.hooks_dir)
        os.environ["FTASK_DB"] = self.db
        os.environ.pop("FTASK_BY", None)
        os.environ.pop("FTASK_IN_HOOK", None)

        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(restore)

    def _clean(self):
        try:
            self._tmp.cleanup()
        except OSError:
            if not WINDOWS:         # there Chrome, or a database a test left open, lets go of its files late
                raise

    def sign_in(self):
        """Every http.client request this test makes carries a human session for `self.srv`, as the board's
        browser does after the passphrase. `sign_out()` removes it."""
        self.sign_out()
        self.session_token = self.srv.app.sessions.create()
        original, request = _with_session(self.session_token)
        http.client.HTTPConnection.request = request
        self._orig_request = original
        self.addCleanup(self.sign_out)

    def sign_out(self):
        if getattr(self, "_orig_request", None):
            http.client.HTTPConnection.request = self._orig_request
            self._orig_request = None

    def env(self, extra=None):
        e = dict(os.environ, FTASK_DB=self.db, FTASK_HOOKS_DIR=str(self.hooks_dir))
        e.pop("FTASK_BY", None)
        e.update(extra or {})
        return e

    def ftask(self, *args, input=None, env=None, check=None):
        p = subprocess.run([sys.executable, FTASK, *args], capture_output=True, text=True, input=input,
                           env=self.env(env), timeout=60)
        if check is not None:
            self.assertEqual(p.returncode, check, f"args={args} stdout={p.stdout!r} stderr={p.stderr!r}")
        return p

    def spawn(self, *args, env=None):
        """Start ftask in the background (for `wait`); returns the Popen."""
        p = subprocess.Popen([sys.executable, FTASK, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, env=self.env(env))

        def reap():
            if p.poll() is None:
                p.kill()
                p.wait()
            for f in (p.stdout, p.stderr):
                if f:
                    f.close()
        self.addCleanup(reap)
        return p

    def write_hook(self, name, body):
        p = self.hooks_dir / name
        return shell_script(p, body, self.tmp)
