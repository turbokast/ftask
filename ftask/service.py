"""Optional background-service installers: a systemd user unit (Linux), a launchd agent (macOS) or an
entry in the user's own start-up apps (Windows).

`ftask serve` works fine in a terminal; these only keep it running across logins. Nothing here is needed to use ftask.
"""
from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import auth, osdep, paths
from .store import FtaskError, ValidationError, default_db_path

UNIT_NAME = "ftask.service"
LAUNCHD_LABEL = "ftask.serve"
START_WAIT_S = 30
RUN_KEY, RUN_NAME = r"Software\Microsoft\Windows\CurrentVersion\Run", "ftask"


def default_manager() -> str:
    if sys.platform == "darwin":
        return "launchd"
    if sys.platform.startswith("linux"):
        return "systemd"
    if osdep.WINDOWS:
        return "windows"
    raise ValidationError("no service manager known for this platform; run `ftask serve` yourself")


def ftask_argv() -> list[str]:
    """Absolute command that starts ftask: the installed script if it is on PATH, else this interpreter -m ftask."""
    exe = shutil.which("ftask")
    if exe:
        return [os.path.abspath(exe)]
    return [sys.executable, "-m", "ftask"]


def serve_argv(host: str, port: int, allow_hosts=()) -> list[str]:
    argv = ftask_argv() + ["serve", "--host", host, "--port", str(port)]
    for name in allow_hosts or ():
        argv += ["--allow-host", name]
    return argv


def _sd_quote(arg: str) -> str:
    if arg and not any(c in arg for c in ' \t"\'\\%$'):
        return arg
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$") + '"'


def render_systemd(argv: list[str], env: dict[str, str] | None = None) -> str:
    lines = [
        "[Unit]",
        "Description=ftask web UI (human-in-the-loop task inbox for AI agents)",
        "",
        "[Service]",
        "Type=simple",
        "ExecStart=" + " ".join(_sd_quote(a) for a in argv),
        "Restart=on-failure",
        "RestartSec=2",
        "Environment=PYTHONUNBUFFERED=1",
    ]
    for k, v in (env or {}).items():
        lines.append("Environment=" + _sd_quote(f"{k}={v}"))
    lines += ["NoNewPrivileges=true", "PrivateTmp=true", "", "[Install]", "WantedBy=default.target", ""]
    return "\n".join(lines)


def render_launchd(argv: list[str], env: dict[str, str] | None = None, log: Path | None = None) -> str:
    log = log or (paths.data_dir() / "serve.log")
    plist = {
        "Label": LAUNCHD_LABEL,
        "ProgramArguments": argv,
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 5,
        "StandardOutPath": str(log),
        "StandardErrorPath": str(log),
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1", **(env or {})},
    }
    return plistlib.dumps(plist).decode()


def unit_path(manager: str) -> Path:
    if manager == "systemd":
        base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        return Path(base) / "systemd" / "user" / UNIT_NAME
    return Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"


def _run(cmd: list[str], check=True) -> subprocess.CompletedProcess:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True)
    except FileNotFoundError:
        raise FtaskError(f"{cmd[0]} not found; is this the right service manager? (see --manager)")
    if check and p.returncode != 0:
        raise FtaskError(f"{' '.join(cmd)} failed: {(p.stderr or p.stdout).strip()}")
    return p


# ---------------------------------------------------------------- Windows
#
# An entry under the user's own Run key: Windows starts it at sign-in, it needs no administrator, and Task Manager lists it
# under Startup apps. (Task Scheduler may ask for an administrator.) The entry runs `ftask _background` without a window,
# which keeps `ftask serve` going and starts it again if it falls over, as systemd and launchd do.

def _settings_file() -> Path:
    return paths.data_dir() / "service.json"


def _running_file() -> Path:
    return paths.data_dir() / "service-running.json"


def _need_windows() -> None:
    if not osdep.WINDOWS:
        raise ValidationError("--manager windows works only on Windows")


def background_argv() -> list[str]:
    """This interpreter without a console window (pythonw.exe lies beside python.exe, also in a virtual environment)."""
    quiet = Path(sys.executable).with_name("pythonw.exe")
    return [str(quiet) if quiet.is_file() else sys.executable, "-m", "ftask", "_background"]


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    osdep.replace(tmp, path)


def _background_pid():
    """The process that keeps the board running, or None."""
    r = _read_json(_running_file())
    pid, start = r.get("pid"), r.get("start")
    return pid if isinstance(pid, int) and start and osdep.pid_start(pid) == start and osdep.pid_alive(pid, start) else None


def _run_entry(value=None, remove=False):
    """Read, write or remove the start-up entry. Returns what was there."""
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ | winreg.KEY_WRITE) as key:
        try:
            old = winreg.QueryValueEx(key, RUN_NAME)[0]
        except FileNotFoundError:
            old = None
        if value is not None:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, value)
        elif remove and old is not None:
            winreg.DeleteValue(key, RUN_NAME)
    return old


def _stop_background() -> bool:
    """Ends the running board, if there is one. True when it did."""
    pid = _background_pid()
    if pid and not osdep.end_process(pid, _read_json(_running_file()).get("start", "")):
        raise FtaskError(f"the running board (process {pid}) could not be stopped; end it in Task Manager and try again")
    return bool(pid)


def _start_background():
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, cwd=str(Path.home()))
    flags = osdep.NO_WINDOW | osdep.NEW_GROUP
    try:        # out of the job of the terminal or agent that runs this, which may end everything in it when it closes
        return subprocess.Popen(background_argv(), creationflags=flags | osdep.BREAKAWAY, **kw)
    except OSError:
        return subprocess.Popen(background_argv(), creationflags=flags, **kw)


def _install_windows(host, port, print_only, start, allow_hosts) -> int:
    entry = subprocess.list2cmdline(background_argv())
    conf = {"serve": serve_argv(host, port, allow_hosts)[len(ftask_argv()):],
            "db": os.path.abspath(default_db_path())}
    if print_only:
        print(f"# would write {_settings_file()}\n{json.dumps(conf)}\n# would add the start-up entry HKEY_CURRENT_USER\\{RUN_KEY}\\{RUN_NAME}\n{entry}")
        return 0
    _need_windows()
    if "windowsapps" in os.path.normcase(sys.base_prefix):
        raise FtaskError("this Python comes from the Microsoft Store, which keeps what a program sets at sign-in to itself, so the board would "
                         "not start: install Python from https://www.python.org/downloads/ and ftask with that one, or run `ftask serve` yourself")
    if len(entry) > 260:        # Windows runs no longer one
        raise FtaskError(f"the path of this Python is too long for a start-up entry: {entry}")
    if start:
        ours = _stop_background()
        taken = _in_the_way(host, port, 10 if ours else 0)        # Windows closes the old board's port a moment later
        if taken:
            if ours:        # its settings are still as they were
                _start_background()
            _refuse_taken(taken, port)
    _write_json(_settings_file(), conf)
    _run_entry(entry)
    print(f"added ftask to your start-up apps (log: {paths.data_dir() / 'serve.log'})")
    if not start:
        print("not started (--no-start); it starts when you next sign in to Windows")
        return 0
    proc = _start_background()
    _wait_until_up(host, port, str(paths.data_dir() / "serve.log"), lambda: proc.poll() is None)
    return 0


def run_background() -> int:
    """`ftask _background`: keep the board running until it ends by itself without a fault."""
    _need_windows()
    conf = _read_json(_settings_file())
    if not isinstance(conf.get("serve"), list) or not conf.get("db"):
        return 2
    end = time.monotonic() + 5
    while not (alone := osdep.only_one(paths.data_dir() / "service.lock")):        # held until this process ends
        if time.monotonic() > end:                                                 # not one that is just ending, then
            return 0
        time.sleep(0.2)
    if not osdep.children_end_with_me():             # a board that outlives this process could not be stopped again
        with open(paths.data_dir() / "serve.log", "a", encoding="utf-8") as out:
            out.write("ftask: not started: Windows refused the group that ends the board together with its keeper. Run `ftask serve` yourself.\n")
        return 1
    _write_json(_running_file(), {"pid": os.getpid(), "start": osdep.pid_start(os.getpid())})
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8", "FTASK_DB": conf["db"]}
    log, pause = paths.data_dir() / "serve.log", 5
    while True:
        try:
            if log.stat().st_size > 1_000_000:
                osdep.replace(log, log.with_name("serve.log.1"))
        except OSError:
            pass
        began = time.monotonic()
        with open(log, "ab") as out:
            rc = subprocess.Popen([sys.executable, "-m", "ftask", *conf["serve"]], stdin=subprocess.DEVNULL, stdout=out,
                                  stderr=subprocess.STDOUT, env=env, cwd=str(Path.home()), creationflags=osdep.NO_WINDOW).wait()
        if rc == 0:
            return 0
        pause = 5 if time.monotonic() - began > 60 else min(pause * 2, 300)
        time.sleep(pause)


def _uninstall_windows() -> int:
    _need_windows()
    had = _run_entry(remove=True)
    _stop_background()
    for f in (_settings_file(), _running_file()):
        try:
            f.unlink()
        except FileNotFoundError:
            pass
    print("removed ftask from your start-up apps" if had else "nothing to remove: ftask is not in your start-up apps")
    return 0


def _status_windows() -> int:
    _need_windows()
    print("start-up entry: " + ("installed" if _run_entry() else "not installed"))
    running = bool(_background_pid())
    print("running" if running else "not running")
    return 0 if running else 3


# ---------------------------------------------------------------- all systems

def _answers(host: str, port: int) -> bool:
    import socket
    where = {"0.0.0.0": "127.0.0.1", "": "127.0.0.1", "localhost": "127.0.0.1", "::": "::1"}.get(host, host)
    try:
        with socket.create_connection((where, port), timeout=1):
            return True
    except OSError:
        return False


def _in_the_way(host: str, port: int, wait_s: float = 0) -> str:
    """The first address the board needs on which something listens already ('' when they are free): the board holds both addresses of
    localhost and does not start without them (server.other_side). `wait_s`: how long an old board of ours may take to let go."""
    from .server import OTHER_LOCALHOST
    end = time.monotonic() + wait_s
    while True:
        taken = next((a for a in (host, OTHER_LOCALHOST.get(host)) if a is not None and _answers(a, port)), None)
        if taken is None:
            return ""
        if time.monotonic() >= end:
            return f"[{taken}]:{port}" if ":" in taken else f"{taken or '0.0.0.0'}:{port}"
        time.sleep(0.2)


def _refuse_taken(at: str, port: int):
    raise FtaskError(f"something already listens on {at}, so the board could not start there. Is it your own `ftask serve`? Stop it, then run this "
                     f"again. If you are not sure what it is, do not open http://localhost:{port}: choose another port with --port")


def _served_at(content: str, manager: str):
    """(host, port) from an installed file, None when it cannot be read."""
    import re
    args = re.findall(r"<string>(.*?)</string>" if manager == "launchd" else r"\S+", content)
    try:
        return args[args.index("--host") + 1], int(args[args.index("--port") + 1])
    except (ValueError, IndexError):
        return None


def _wait_until_up(host: str, port: int, log: str, alive=lambda: True) -> None:
    end = time.monotonic() + START_WAIT_S
    while time.monotonic() < end and alive():
        if _answers(host, port):
            print(f"running: http://{'[%s]' % host if ':' in host else host}:{port}")
            return
        time.sleep(0.2)
    raise FtaskError(f"the board did not start; see {log}")


def install(manager: str, host: str, port: int, print_only: bool, start: bool, allow_hosts=()) -> int:
    if auth.no_scrypt() and not print_only:     # before the running board is stopped for one that cannot start
        raise FtaskError(auth.no_scrypt())
    if manager == "windows":
        return _install_windows(host, port, print_only, start, allow_hosts)
    default_db_path()       # refuses a wrong name for FTASK_DB, which the service would not get either
    env = {"FTASK_DB": os.environ["FTASK_DB"]} if os.environ.get("FTASK_DB") else {}
    argv = serve_argv(host, port, allow_hosts)
    text = render_systemd(argv, env) if manager == "systemd" else render_launchd(argv, env)
    target = unit_path(manager)
    if print_only:
        print(f"# would write {target}")
        sys.stdout.write(text)
        return 0
    domain = f"gui/{os.getuid()}"
    program = "systemctl" if manager == "systemd" else "launchctl"
    if start and not shutil.which(program):     # before anything is written: a file left behind would start nothing
        raise FtaskError(f"{program} not found, so nothing here can keep the board running (a container, or WSL without systemd?). "
                         "Nothing was written. Run `ftask serve` yourself and leave it running. (Another manager: see --manager)")
    if manager == "launchd":
        log = str(paths.data_dir() / "serve.log")
    else:
        log = f"`journalctl --user -u {UNIT_NAME}`"

    def write(content):
        target.parent.mkdir(parents=True, exist_ok=True)
        if manager == "launchd":
            paths.data_dir().mkdir(parents=True, exist_ok=True)
        target.write_text(content)

    if not start:
        write(text)
        print(f"wrote {target}\nnot started (--no-start)")
        return 0

    def stop() -> bool:
        if manager == "launchd":
            return _run(["launchctl", "bootout", f"{domain}/{LAUNCHD_LABEL}"], check=False).returncode == 0
        ours = _run(["systemctl", "--user", "is-active", UNIT_NAME], check=False).returncode == 0
        if ours:
            _run(["systemctl", "--user", "stop", UNIT_NAME])
        return ours

    before = target.read_text() if target.exists() else None
    ours = stop()       # an older board of this service has the port: it goes first, and comes back when the new one cannot take its place
    try:
        taken = _in_the_way(host, port, 10 if ours else 0)
        if taken:
            _refuse_taken(taken, port)
        write(text)
        print(f"wrote {target}")
        if manager == "systemd":
            _run(["systemctl", "--user", "daemon-reload"])
            _run(["systemctl", "--user", "enable", "--now", UNIT_NAME])
            _run(["systemctl", "--user", "restart", UNIT_NAME])
        else:
            _run(["launchctl", "bootstrap", domain, str(target)])
        _wait_until_up(host, port, log)
    except (FtaskError, OSError) as e:
        why = str(e)
        if ours and before is not None:
            try:
                stop()
                if not target.exists() or target.read_text() != before:
                    write(before)
                if manager == "systemd":
                    _run(["systemctl", "--user", "daemon-reload"], check=False)
                    _run(["systemctl", "--user", "start", UNIT_NAME])
                else:
                    _run(["launchctl", "bootstrap", domain, str(target)])
                at, end = _served_at(before, manager), time.monotonic() + START_WAIT_S
                while at and not (up := _answers(*at)) and time.monotonic() < end:
                    time.sleep(0.2)
                why += ("\nThe board you had runs again, with its old settings." if at and up else
                        f"\nThe board you had was asked to start again, but it does not answer yet; see {log}")
            except (FtaskError, OSError) as e2:
                why += f"\nThe board you had could not be started again: {e2}"
        raise FtaskError(why)
    return 0


def uninstall(manager: str) -> int:
    if manager == "windows":
        return _uninstall_windows()
    target = unit_path(manager)
    if manager == "systemd":
        _run(["systemctl", "--user", "disable", "--now", UNIT_NAME], check=False)
    else:
        _run(["launchctl", "bootout", f"gui/{os.getuid()}/{LAUNCHD_LABEL}"], check=False)
    if target.exists():
        target.unlink()
        print(f"removed {target}")
    else:
        print(f"nothing to remove at {target}")
    if manager == "systemd":
        _run(["systemctl", "--user", "daemon-reload"], check=False)
    return 0


def status(manager: str) -> int:
    if manager == "windows":
        return _status_windows()
    target = unit_path(manager)
    print(f"{target}: {'installed' if target.exists() else 'not installed'}")
    if manager == "systemd":
        p = _run(["systemctl", "--user", "is-active", UNIT_NAME], check=False)
    else:
        p = _run(["launchctl", "print", f"gui/{os.getuid()}/{LAUNCHD_LABEL}"], check=False)
        print("loaded" if p.returncode == 0 else "not loaded")
        return 0 if p.returncode == 0 else 3
    print(p.stdout.strip() or p.stderr.strip())
    return 0 if p.returncode == 0 else 3
