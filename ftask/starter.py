"""Start an agent for an ask that none has picked up. Off until somebody writes `start_agents` in settings.json in the config folder:

    {"start_agents": {
        "Codex": {"command": ["codex", "exec", ["-m", "{model}"], "{prompt}"], "folder": "~/work/website"}},
     "start_default": "Codex"}

The names are those of the Ask page. A list inside `command` is left out when the choice it names ({model}, {effort}) was left open.
`folder` is where the agent runs; `minutes` (60) is how long it may. `start_default` is started for an ask that names no agent; without it
those wait on the board. Only this file can switch it on: not the board, not a task, not an agent's tool, not an environment variable.

What happens: they write an ask, or another message on one. `ftask _start-agent` waits GRACE_S, so that an agent that is already open can take
it, and does nothing when one has read, taken or answered it. Else it writes down that it starts one (Store.start_claim: one message starts one
agent, ever; another message can start another) and starts the program, without a shell, one per ask and MAX_AT_ONCE in all. The program never
outlives this process, unless that is killed outright.
Its output goes to a file next to the database. When it ends without an answer, the ask says so, and still counts as unanswered.
Only for the per-user database, and never on a hosted board."""
from __future__ import annotations

import json
import os
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from . import hooks, osdep, paths, settings
from . import store as st

ACTOR = "board/start"
GRACE_S, MAX_AT_ONCE, MINUTES = 20.0, 2, 60
WAIT_FOR_SLOT_S = 2 * 3600
# no double quotes in it: on Windows an agent that is a .cmd file could not be given them (osdep.check_batch_args)
PROMPT = ("The human you work for asked for something on their ftask board (id {id}): run `ftask show {id}` and read it, also what it says about who "
          "should do it. Then run `ftask take {id}`, do the work, send your answer with `ftask reply {id}` and the text after it in quotes, and close it with "
          "`ftask done {id}` when nothing is left. You were started because no agent had taken it, and it is reserved for you: when ftask says that {by} is working on it, "
          "that is you. You run with the model and effort they chose as far "
          "as your settings allow: say nothing about those. Is it meant for another agent and you cannot hand it "
          "over, say that in a reply and leave it open. Nobody is at this terminal: what you need from the human goes on the board (`ftask add`), and "
          "then you stop.")


def _settings(db_path):
    """The settings file, or None for a database that is not the per-user one."""
    try:
        real = Path(db_path).resolve() == hooks.real_default_db().resolve()
    except OSError:
        real = False
    return paths.config_dir() / "settings.json" if real else None


def config(db_path) -> dict:
    """{"agents": {name: {"command", "folder", "minutes"}}, "default": name or ""}; empty when it is off or the file says something else."""
    p = _settings(db_path)
    try:
        d = json.loads(osdep.read_text(p)) if p else {}
    except (OSError, ValueError):
        d = {}
    agents = {}
    given = d.get("start_agents") if isinstance(d, dict) else None
    for name, a in (given.items() if isinstance(given, dict) else ()):
        cmd = a.get("command") if isinstance(a, dict) else None
        if (isinstance(cmd, list) and cmd and isinstance(cmd[0], str)
                and all(isinstance(x, str) or (isinstance(x, list) and all(isinstance(y, str) for y in x)) for x in cmd)):
            m = a.get("minutes")
            agents[name] = {"command": cmd, "folder": str(a.get("folder") or "~"),
                            "minutes": m if isinstance(m, (int, float)) and not isinstance(m, bool) and 0 < m <= 1440 else MINUTES}
    default = d.get("start_default") if agents else ""
    return {"agents": agents, "default": default if isinstance(default, str) and default in agents else ""}


def on(db_path) -> bool:
    return bool(config(db_path)["agents"])


def which(cfg, wanted):
    """The name of the agent to start for this choice, or None."""
    name = (wanted or {}).get("agent") or ""
    if not name:
        return cfg["default"] or None
    return next((n for n in cfg["agents"] if n.lower() == name.lower()), None)


def argv(command, wanted, prompt) -> list:
    """The program and its arguments. Values are put in whole arguments of a list, never through a shell; routing.py has checked them."""
    w = wanted or {}
    fill = {"{model}": w.get("model") or "", "{effort}": w.get("effort") or "", "{prompt}": prompt}

    def put(x):
        for k in ("{model}", "{effort}"):
            x = x.replace(k, fill[k])
        return x.replace("{prompt}", prompt)                 # last, so nothing inside it is filled in
    out = []
    for part in command:
        if isinstance(part, list):
            if any(k in x and not v for x in part for k, v in fill.items()):
                continue
            out += [put(x) for x in part]
        else:
            out.append(put(part))
    return out


def spawn(db_path, ref, seq) -> None:
    """From the hook runner: the wait and the agent get a process of their own."""
    root = str(Path(__file__).resolve().parent.parent)
    env = dict(os.environ, PYTHONPATH=root + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else ""))
    subprocess.Popen([sys.executable, "-m", "ftask", "--db", str(db_path), "_start-agent", ref, "--seq", str(seq)], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, env=env, cwd=str(Path.home()), **osdep.own_group())


def _lock(path):
    """The file, open and locked until it is closed or this process ends, or None when another has it."""
    if osdep.WINDOWS:
        return osdep.only_one(path)
    import fcntl
    f = open(os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600), "r+b")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        return None


@contextmanager
def _locked(path, until):
    """The open lock file, or None when it is still held at `until`."""
    while not (f := _lock(path)):
        if time.monotonic() >= until:
            yield None
            return
        time.sleep(1)
    with f:
        yield f


def _born(pid) -> str:
    """When the process with this number was started, "" when there is none: with it, a number given out again is not taken for the old one."""
    try:
        out = subprocess.run(["ps", "-o", "stat=,lstart=", "-p", str(pid)], capture_output=True, text=True, env=dict(os.environ, LC_ALL="C")).stdout.split(None, 1)
    except OSError:
        return ""
    return out[1].strip() if len(out) == 2 and not out[0].startswith("Z") else ""


def _write_down(lock, d) -> None:
    lock.seek(0)
    lock.truncate()
    lock.write(json.dumps(d).encode() if d else b"")
    lock.flush()


def _outlived(lock, until) -> bool:
    """Wait for an agent that is still at work although its starter was killed outright, and end it when its time is up. False: it is still
    there at `until`. Not on Windows, where it ends with its starter."""
    try:
        d = {} if osdep.WINDOWS else json.loads(lock.read() or b"{}")
        pid, born, ends = d.get("pid"), d.get("born"), d.get("ends", 0)
    except ValueError:                                          # killed while it wrote this down
        return True
    while pid and born and _born(pid) == born:
        if time.monotonic() >= until:
            return False
        if time.time() >= ends:
            try:
                os.killpg(pid, signal.SIGTERM if time.time() < ends + 5 else signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        time.sleep(1)
    return True


@contextmanager
def _slot(folder, until):
    """One of MAX_AT_ONCE places."""
    while True:
        for i in range(MAX_AT_ONCE):
            with _locked(folder / ("slot-%d.lock" % i), 0) as f:
                if f is not None:
                    yield True
                    return
        if time.monotonic() >= until:
            yield False
            return
        time.sleep(2)


def run(db_path, ref, seq, grace=None) -> str:
    """What `ftask _start-agent` does; returns what became of it, for the log."""
    store = st.Store(db_path)
    if not on(db_path):
        return "off"
    time.sleep(float(os.environ.get("FTASK_START_AFTER") or GRACE_S) if grace is None else grace)
    t = store.get(ref)
    folder = Path(db_path).parent / "agents"
    folder.mkdir(mode=0o700, exist_ok=True)
    until = time.monotonic() + WAIT_FOR_SLOT_S
    with _locked(folder / (t["id"] + ".lock"), until) as mine, _slot(folder, until) as slot:
        if mine is None or not slot or not _outlived(mine, until):
            return "gave up: other agents were still running"
        t, cfg = store.get(ref), config(db_path)             # looked at only now: it may have been switched off, or an agent have taken it, meanwhile
        name = which(cfg, t.get("wanted"))
        if not name:
            return "nobody to start for this ask"
        by, session = _name(name), secrets.token_hex(16)
        if not store.start_claim(t["id"], seq, name, by, session):
            return "not needed: an agent has it or was started for it, they wrote again, or it is closed"
        try:
            return _start(store, t, name, cfg["agents"][name], folder, seq, session, mine)
        except BaseException:
            _patiently(store.start_ended, t["id"], seq, session)       # whatever it was, nobody is on it now
            raise


def _name(agent) -> str:
    """What a started agent is called on the board."""
    return "started/" + ("".join(c if c.isalnum() else "-" for c in agent.lower()).strip("-") or "agent")


def _child_env(store, name, session) -> dict:
    """The agent's surroundings: nothing of the session that happened to start this, but the board's own settings."""
    keep = set(settings.ENV.values())
    env = {k: v for k, v in os.environ.items() if k in keep or (
        not k.startswith(("FTASK_", "CLAUDE")) and k not in ("AI_AGENT", "CODEX_THREAD_ID", "PYTHONPATH"))}
    env.update(FTASK_DB=str(store.path), FTASK_BY=_name(name), FTASK_SESSION=session)
    local = str(Path.home() / ".local" / "bin")
    if local not in env.get("PATH", "").split(os.pathsep):
        env["PATH"] = local + os.pathsep + env.get("PATH", "/usr/local/bin:/usr/bin:/bin")
    return env


def _patiently(write, *a) -> None:
    """A write that matters, on a board that may be busy for a while."""
    for left in range(4, -1, -1):
        try:
            return write(*a)
        except (st.DatabaseBusy, sqlite3.OperationalError):
            if not left:
                raise
            time.sleep(1)


def _end(p) -> None:
    """End the agent and what it left running: it is a process group of its own. On Windows what outlived the agent itself ends with this
    process (_ends_with_me)."""
    if osdep.WINDOWS:
        return osdep.end_group(p)
    for sig, pause in ((signal.SIGTERM, 5), (signal.SIGKILL, 0)):
        try:
            os.killpg(p.pid, sig)
        except (ProcessLookupError, PermissionError):          # nothing left (macOS says it the second way)
            break
        try:
            p.wait(timeout=pause)
        except subprocess.TimeoutExpired:
            pass
    p.wait()


def _ends_with_me() -> bool:
    """Windows gives this process no word before it is ended, so everything it starts is tied to it."""
    return not osdep.WINDOWS or bool(osdep._job) or osdep.children_end_with_me()


class _Stopped(Exception):
    """This process was told to end."""


@contextmanager
def _told_to_stop():
    """Gives a function to call once there is an agent to end. SIGTERM, SIGINT and SIGHUP raise _Stopped from then on; one that came earlier does so at that call."""
    came, armed, old = [], [], {}

    def on_signal(signum, frame):
        came.append(signum)
        if armed:
            armed.clear()                                       # once: what follows is the cleaning up
            raise _Stopped()

    def arm():
        armed.append(1)
        if came:
            armed.clear()
            raise _Stopped()
    for sig in (signal.SIGTERM, signal.SIGINT, *([signal.SIGHUP] if hasattr(signal, "SIGHUP") else [])):
        try:
            old[sig] = signal.signal(sig, on_signal)
        except ValueError:                                      # not the main thread (tests)
            break
    try:
        yield arm
    finally:
        armed.clear()
        for sig, h in old.items():
            signal.signal(sig, h)


def _start(store, t, name, agent, folder, seq, session, lock) -> str:
    """`lock` is the ask's lock file. Which agent runs is written in it: it lives on when this process is killed outright (not on Windows),
    and nobody is started beside it (_outlived; Store.start_claim takes it that an agent started earlier is gone)."""
    cmd = argv(agent["command"], t.get("wanted"), PROMPT.replace("{id}", t["id"]).replace("{by}", _name(name)))
    env = _child_env(store, name, session)
    log, where = folder / ("%s-%d.log" % (t["id"], seq)), Path(agent["folder"])
    try:
        where = where.expanduser()
    except RuntimeError:                                        # ~somebody who is not a user here: there is no such folder
        pass

    def ended(why):
        _patiently(store.start_ended, t["id"], seq, session, why)
    exe = (osdep.find_program if osdep.WINDOWS else shutil.which)(cmd[0], path=env["PATH"])
    if not exe or not where.is_dir():
        ended("%s could not be started: %s. Look at start_agents in settings.json." % (
            name, "there is no folder %s" % agent["folder"] if exe else "there is no program %s here" % cmd[0]))
        return "cannot start %s" % name
    p, said = None, "was stopped"
    with _told_to_stop() as arm:
        try:
            osdep.check_batch_args([exe, *cmd[1:]])
            if not _ends_with_me():
                raise OSError("Windows refused the group that ends it together with ftask")
            with open(os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | osdep.O_BINARY, 0o600), "wb") as out:
                p = subprocess.Popen([exe, *cmd[1:]], stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=env, cwd=str(where),
                                     close_fds=True, **osdep.own_group())
            if not osdep.WINDOWS:
                _write_down(lock, {"pid": p.pid, "born": _born(p.pid), "ends": time.time() + agent["minutes"] * 60})
            arm()
            try:
                store.record_delivery(t["id"], "responder", seq, actor=ACTOR)
            except (st.FtaskError, sqlite3.Error):
                pass                                            # only the mark under their message
            try:
                said = "ended with code %d" % p.wait(timeout=agent["minutes"] * 60)
            except subprocess.TimeoutExpired:
                said = "was stopped after %g minutes" % agent["minutes"]
        except _Stopped:
            pass
        except (OSError, ValueError) as e:
            if p is None:
                ended("%s could not be started: %s. Look at start_agents in settings.json." % (name, getattr(e, "strerror", None) or (str(e) if isinstance(e, OSError) else "the command cannot be run")))
                return "cannot start %s: %s" % (name, e)
            raise
        finally:                                                # whatever went wrong above, no agent is left running that nobody looks after
            if p is not None:
                _end(p)
                if not osdep.WINDOWS:
                    _write_down(lock, None)
                ended("" if _patiently(store.answered, t["id"], seq) else "%s was started for this and %s without an answer. Its output is in %s." % (name, said, log))
    return "%s %s" % (name, said)
